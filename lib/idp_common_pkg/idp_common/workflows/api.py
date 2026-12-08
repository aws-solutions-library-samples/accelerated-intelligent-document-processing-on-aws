# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Workflow API: who may call each operation, and what each one does.

Two routes reach it, and both end here (see ``docs/workflows-api.md``):

* the host REST API's ``POST /op/{field}``, Cognito-authenticated, which the host
  dispatcher forwards as a resolver-shaped event carrying the caller's ID token
  (``identity.idToken``); the caller is read from that token once
  :func:`principal_from_id_token` has verified it, never from the event's claims;
* the workflows stack's own REST API, ``AWS_IAM``-authenticated, whose proxy event
  carries the SigV4 caller's ARN.

Authorization is in two layers (D-16). The operation layer admits a person by Cognito
group and a service by the service roles registered for its IAM role; nothing else is
admitted, and a request with no identity at all is refused. The resource layer then
compares the case or revision a caller names with its owner where an owner applies: a
``case-starter`` service reads only the cases it started. People in v1 read every
workflow and case their group admits (role scoping across workflows is deferred, A-16),
and a Viewer does not see test cases.

Every operation the contract names is declared here. One whose slice has not shipped
answers ``UnknownOperation`` to a caller its groups admit, so a client can tell "not
switched on yet" from "not allowed".
"""

from __future__ import annotations

import base64
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

from .calibration import (
    CalibrationConflict,
    CalibrationError,
    CalibrationNotFound,
    CalibrationStore,
)
from .cases import (
    ALL_INDEX,
    WF_INDEX,
    CaseError,
    CaseNotFound,
    CaseStore,
    ConcurrentEvent,
)
from .definitions import (
    DefinitionConflict,
    DefinitionError,
    DefinitionNotFound,
    DefinitionStore,
    validate_document_issues,
)
from .metrics import WorkflowMetrics, error_code, seconds_between
from .policies import AccumulatorConflict, PolicyError, PolicyNotFound, PolicyStore
from .service_roles import (
    SERVICE_ROLES,
    NoPendingRegistration,
    ServiceRoleError,
    ServiceRoleStore,
)
from .tasks import (
    LIVE_STATUSES,
    MAX_DRAFT_CHARS,
    TASK_INDEX,
    TASK_STATUSES,
    TaskConflict,
    TaskNotFound,
    TaskStore,
    editable_drafts,
    task_view,
    waiting_on_task,
)

logger = logging.getLogger(__name__)

ADMIN, AUTHOR, VIEWER = "Admin", "Author", "Viewer"
#: The groups that author and test workflows, and so may see test cases.
TEST_CASE_GROUPS = frozenset({ADMIN, AUTHOR})
PEOPLE_ALL = frozenset({ADMIN, AUTHOR, VIEWER})
PEOPLE_WRITE = frozenset({ADMIN, AUTHOR})


class WorkflowApiError(Exception):
    """An error with the ``errorType`` the API reports for it."""

    error_type = "InternalError"
    status = 500


class Unauthorized(WorkflowApiError, PermissionError):
    error_type, status = "Unauthorized", 403


class BadRequest(WorkflowApiError, ValueError):
    error_type, status = "BadRequest", 400


class NotFound(WorkflowApiError, LookupError):
    error_type, status = "ResourceNotFound", 404


class Conflict(WorkflowApiError):
    error_type, status = "Conflict", 409


class ModelRefused(WorkflowApiError, ValueError):
    error_type, status = "ModelRefused", 400


class UnknownOperation(WorkflowApiError):
    error_type, status = "UnknownOperation", 404


class Unavailable(WorkflowApiError):
    """A read the table cannot serve yet. On the Cognito route it is raised as
    ``idp_common.api_adapter.ReportedServerError``, so the host dispatcher passes the
    message through (as a 500); the IAM route answers 503."""

    error_type, status = "Unavailable", 503


def index_building(error: Exception, index: str) -> Optional[Unavailable]:
    """``Unavailable`` when ``error`` is DynamoDB refusing to read a global secondary
    index that is still backfilling (after a deploy that added it), else None."""
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return None
    details = response.get("Error") or {}
    if details.get("Code") != "ValidationException" or "backfilling" not in str(
        details.get("Message") or ""
    ):
        return None
    return Unavailable(
        f"the {index} index is still being built after a deploy; retry in a few minutes"
    )


@dataclass(frozen=True)
class Principal:
    """Who is calling. ``id`` is the Cognito sub or the IAM role ARN.

    ``kind`` ``system`` is a trigger (``triggers.TriggerRunner``), which calls
    ``start_case`` directly; ``call`` refuses it, so no route can claim to be one."""

    kind: str  # "user", "service" or "system"
    id: str
    groups: frozenset[str] = frozenset()
    roles: frozenset[str] = frozenset()
    email: str = ""

    def actor(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True)
class Operation:
    name: str
    groups: frozenset[str]
    roles: frozenset[str] = frozenset()
    handler: Optional[Callable[["Api", Principal, Mapping[str, Any]], Any]] = None
    #: True when only a signed-in person may call it, whatever service roles exist.
    people_only: bool = False


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

_ASSUMED_ROLE = re.compile(
    r"^arn:(aws[a-z-]*):sts::(\d{12}):assumed-role/([\w+=,.@-]+)/[\w+=,.@-]+$"
)
_ROLE = re.compile(
    r"^arn:(aws[a-z-]*):iam::(\d{12}):role/(?:[\w+=,.@/-]*/)?([\w+=,.@-]+)$"
)


def role_key(arn: str) -> Optional[str]:
    """``<partition>:<account>:<role name>`` for a role ARN or an assumed-role session ARN.

    An assumed-role ARN omits the role's path, so roles are matched by account and name;
    IAM role names are unique per account, so the match is exact.
    """
    for pattern in (_ASSUMED_ROLE, _ROLE):
        match = pattern.match(arn or "")
        if match:
            return ":".join(match.groups())
    return None


def principal_from_claims(claims: Mapping[str, Any]) -> Principal:
    """The person a set of VERIFIED Cognito claims describes.

    Only :func:`principal_from_id_token` should call this on the Cognito route: the
    claims an invocation event carries are whatever its invoker wrote.
    """
    groups = claims.get("cognito:groups") or []
    if isinstance(groups, str):
        groups = [
            g.strip() for g in groups.strip("[]").replace(",", " ").split() if g.strip()
        ]
    sub = str(claims.get("sub") or "")
    if not sub:
        raise Unauthorized("Unauthorized: the request has no verified user")
    return Principal(
        kind="user",
        id=sub,
        groups=frozenset(groups),
        email=str(claims.get("email") or ""),
    )


def principal_from_id_token(
    token: Any,
    *,
    issuer: str,
    audience: str,
    jwks_client: Optional[Any] = None,
) -> Principal:
    """The signed-in person, from a Cognito ID token this function verifies.

    The Cognito route's only source of the caller. Holding ``lambda:InvokeFunction``
    on the Workflow API function is enough to send it any event, so the claims in
    the event are not evidence of anything; a token the user pool signed is. The
    token is verified by :func:`idp_common.cognito_id_token.verify_id_token`
    (signature against the pool's key set, ``iss``, ``aud`` = the web UI's app
    client, ``token_use`` = ``id``, ``exp``, ``sub``) and the principal is built from
    its claims alone.

    Raises ``Unauthorized`` for a missing or rejected token, or when ``issuer`` or
    ``audience`` is empty. The reason is logged at WARNING; the token never is.
    """
    from idp_common.cognito_id_token import IdTokenRejected, verify_id_token

    try:
        claims = verify_id_token(
            token if isinstance(token, str) else "",
            issuer=issuer,
            audience=audience,
            jwks_client=jwks_client,
        )
    except IdTokenRejected as error:
        # IdTokenRejected's text names the check that failed, never the token.
        logger.warning("Rejecting a Workflow API caller: %s", error)
        raise Unauthorized(
            "Unauthorized: the request has no valid sign-in token"
        ) from None
    return principal_from_claims(claims)


ServiceRoleLookup = Callable[[str], frozenset[str]]


def principal_from_iam(caller_arn: str, lookup: ServiceRoleLookup) -> Principal:
    key = role_key(caller_arn)
    if key is None:
        raise Unauthorized(
            "Unauthorized: only an IAM role may call the workflows IAM API"
        )
    roles = frozenset(lookup(key)) & SERVICE_ROLES
    if not roles:
        raise Unauthorized(
            "Unauthorized: this IAM role has no registered workflow service role"
        )
    return Principal(kind="service", id=key, roles=roles)


# ---------------------------------------------------------------------------
# Paging tokens: opaque, and bound to the caller and operation that issued them
# ---------------------------------------------------------------------------


def _encode_token(principal: Principal, op: str, key: Optional[dict]) -> Optional[str]:
    if not key:
        return None
    raw = json.dumps(
        {"p": principal.id, "o": op, "k": key}, default=str, separators=(",", ":")
    )
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode_token(
    principal: Principal, op: str, token: Optional[str]
) -> Optional[dict]:
    if not token:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(token.encode()).decode())
    except (ValueError, UnicodeDecodeError) as error:
        raise BadRequest("nextToken is not one this API issued") from error
    if data.get("p") != principal.id or data.get("o") != op:
        raise BadRequest("nextToken was issued to another caller or operation")
    return data.get("k")


# ---------------------------------------------------------------------------
# The API
# ---------------------------------------------------------------------------


def _str(
    args: Mapping[str, Any], name: str, *, required: bool = True, max_len: int = 128
) -> str:
    value = args.get(name)
    if value is None or value == "":
        if required:
            raise BadRequest(f"{name} is required")
        return ""
    if not isinstance(value, str) or len(value) > max_len:
        raise BadRequest(f"{name} must be text of at most {max_len} characters")
    return value


def _int(
    args: Mapping[str, Any], name: str, *, required: bool = False
) -> Optional[int]:
    value = args.get(name)
    if value is None:
        if required:
            raise BadRequest(f"{name} is required")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise BadRequest(f"{name} must be a positive integer")
    return value


@dataclass
class Api:
    cases: CaseStore
    definitions: DefinitionStore
    #: Evaluates DMN for ``evaluateDecision``; None until the engine is wired.
    evaluate: Optional[Callable[..., Any]] = None
    #: The accelerator policy provider; None on a stack without the policies table.
    policies: Optional[PolicyStore] = None
    #: Service-role registrations; None where the stack has not wired them.
    service_roles: Optional[ServiceRoleStore] = None
    #: Creates revisions' state machines and starts cases; None without the runtime.
    state_machines: Optional[Any] = None
    #: Case-level human tasks; None where the stack has not wired them.
    tasks: Optional[TaskStore] = None
    #: A boto3 ``stepfunctions`` client: ``answerTask`` resumes the execution with
    #: ``SendTaskSuccess``.
    task_callbacks: Optional[Any] = None
    #: The stack's ``WorkflowsAgentModelId``: a compile refuses an agent step that names
    #: another model, which the step function's role may not invoke. Empty to skip.
    agent_model_id: str = ""
    #: A ``KieEngine``: a compile has it compile DMN models, and a rule-set calibration
    #: run evaluates the rule set with it.
    engine: Optional[Any] = None
    #: The workflow metrics (``CasesStarted``, ``TaskWaitSeconds``, …); disabled unless
    #: given.
    metrics: WorkflowMetrics = field(default_factory=WorkflowMetrics)
    #: A ``triggers.TriggerWiring``: activation maps a revision's sqs trigger queues to the
    #: trigger function with it. None where the stack has no trigger function; a
    #: revision with an sqs trigger is then refused, and s3 triggers are only claimed.
    triggers: Optional[Any] = None
    operations: dict[str, Operation] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.operations:
            self.operations = build_operations()

    # --- entry ------------------------------------------------------------------

    def call(self, principal: Principal, op_name: str, args: Mapping[str, Any]) -> Any:
        op = self.operations.get(op_name)
        if op is None:
            # Not a Workflow API operation at all. The host dispatcher refuses these
            # before routing, so this is reachable only on the IAM route.
            raise Unauthorized(
                f"Unauthorized: {op_name} is not a Workflow API operation"
            )
        self._authorize(principal, op)
        if op.handler is None:
            raise UnknownOperation(f"{op_name} is not available on this stack yet")
        return op.handler(self, principal, args)

    @staticmethod
    def _authorize(principal: Principal, op: Operation) -> None:
        if principal.kind == "user":
            if not principal.groups & op.groups:
                raise Unauthorized(f"Unauthorized: your groups do not admit {op.name}")
        elif principal.kind == "service":
            if op.people_only or not principal.roles & op.roles:
                raise Unauthorized(
                    f"Unauthorized: this service role does not admit {op.name}"
                )
        else:  # pragma: no cover - Principal is built only by the two functions above
            raise Unauthorized("Unauthorized")

    # --- resource checks ------------------------------------------------------------

    def _readable_case(self, principal: Principal, case_id: str) -> dict[str, Any]:
        try:
            case = self.cases.get_case(case_id)
        except CaseNotFound as error:
            raise NotFound(f"case {case_id} not found") from error
        if principal.kind == "service":
            # A case-starter reads only what it started; a verdict-confirmer reads any
            # case, because confirming is its purpose and the claim system holds the
            # case number. Not-found and not-yours answer alike.
            if (
                "verdict-confirmer" not in principal.roles
                and case["startedBy"] != principal.actor()
            ):
                raise NotFound(f"case {case_id} not found")
        elif case["test"] and not sees_test_cases(principal):
            raise NotFound(f"case {case_id} not found")
        return case

    # --- handlers ---------------------------------------------------------------------

    def start_case(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        workflow_id = _str(args, "workflowId")
        revision = _int(args, "revision")
        test = bool(args.get("test"))
        inputs = args.get("inputs") or {}
        if not isinstance(inputs, Mapping):
            raise BadRequest("inputs must be an object")
        if principal.kind == "service" and test:
            raise Unauthorized("Unauthorized: test cases are started by people")
        try:
            workflow = self.definitions.get("workflow", workflow_id)
        except DefinitionNotFound as error:
            raise NotFound(f"workflow {workflow_id} not found") from error
        revision = (
            revision
            or workflow["liveRevision"]
            or (workflow["draftRevision"] if test else None)
        )
        if revision is None:
            raise Conflict(
                f"workflow {workflow_id} has no approved revision; start a test case on its draft"
            )
        rev = self.definitions.get_revision("workflow", workflow_id, revision)
        if rev["status"] != "approved" and not test:
            raise Conflict(
                f"revision {revision} of {workflow_id} is {rev['status']}; only a test case may run it"
            )
        if rev["status"] == "retired":
            raise Conflict(f"revision {revision} of {workflow_id} is retired")
        if rev["problems"]:
            raise Conflict(
                f"revision {revision} of {workflow_id} has problems and cannot run"
            )
        schema = (rev["definition"].get("input") or {}).get("schema")
        if schema:
            _validate_json(inputs, schema, rev["definition"].get("schemas") or {})
        identifiers = args.get("identifiers") or {}
        if not isinstance(identifiers, Mapping):
            raise BadRequest("identifiers must be an object")
        declared = {
            name: inputs[name]
            for name in rev["definition"].get("identifiers") or []
            if inputs.get(name) not in (None, "")
        }
        # Explicit identifiers win over the ones the definition reads from inputs.
        identifiers = {**declared, **identifiers}
        try:
            case, created = self.cases.start_case(
                workflow={"id": workflow_id, "revision": revision},
                rule_set=None,
                inputs=inputs,
                identifiers=identifiers,
                started_by=principal.actor(),
                workflow_name=str(
                    rev["definition"].get("name") or workflow.get("name") or ""
                ),
                idempotency_key=_str(
                    args, "idempotencyKey", required=False, max_len=256
                ),
                test=test,
            )
        except CaseError as error:
            raise BadRequest(str(error)) from error
        if created and rev["status"] == "approved":
            self.metrics.case_metric(case, "CasesStarted", 1)
            case = self._execute(case, rev)
        return {**_case_summary(case), "created": created}

    def start_case_for_trigger(
        self, actor: Mapping[str, str], args: Mapping[str, Any]
    ) -> dict[str, Any]:
        """``start_case`` as a trigger's system actor (``triggers.trigger_actor``): the
        same validation, identifiers, idempotency and execution. A refusal is returned
        as ``{"refused": <errorType>}`` rather than raised, and its message, which may
        quote an input, is not returned."""
        principal = Principal(kind="system", id=str(actor["id"]))
        try:
            return self.start_case(principal, args)
        except WorkflowApiError as error:
            return {"refused": error.error_type}

    def _execute(
        self, case: Mapping[str, Any], rev: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Start the case's execution on its revision's state machine. A case whose
        execution cannot start is marked failed with an ``error`` event, so no case is
        left running with nothing running it."""
        from .cases import fold
        from .runtime import StateMachineError

        case_id = case["caseId"]
        arn = rev.get("stateMachineArn")
        try:
            if self.state_machines is None or not arn:
                raise StateMachineError(
                    "NoStateMachine: the revision has no state machine on this stack"
                )
            payload = fold(self.cases.events(case_id))
            execution = self.state_machines.start(arn, case_id, payload)
        except StateMachineError as error:
            code = str(error).split(":", 1)[0] or "StartExecution"
            self.cases.append_event(
                case_id,
                "error",
                actor={"kind": "system", "id": "workflow-runtime"},
                output={
                    "code": code,
                    "message": str(error)[:500],
                },
            )
            self.cases.set_status(case_id, "failed")
            self.metrics.case_metric(
                case, "StepErrors", 1, StepKind="execution", ErrorCode=error_code(code)
            )
            return self.cases.get_case(case_id)
        self.cases.update_meta(case_id, executionArn=execution)
        return self.cases.get_case(case_id)

    def get_case(self, principal: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        case = self._readable_case(principal, _str(args, "caseId"))
        state = self.cases.case_state(case["caseId"])
        out = {
            **_case_summary(case),
            "events": state["events"],
            "documents": state["context"]["documents"],
            "lastSeq": state["atSeq"],
        }
        if case["status"] == "waiting" and self.tasks is not None:
            out["pendingSteps"] = [
                {
                    "stepId": task["stepId"],
                    "kind": "human_task",
                    "since": task["createdAt"],
                    "expiresAt": task["expiresAt"],
                    "dueAt": task["dueAt"],
                    "taskId": task["taskId"],
                }
                for task in self.tasks.case_tasks(case["caseId"])
                if task["status"] in LIVE_STATUSES
            ]
        return out

    def get_case_state(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        case = self._readable_case(principal, _str(args, "caseId"))
        at_seq = _int(args, "atSeq")
        state = self.cases.case_state(case["caseId"], at_seq=at_seq)
        return state

    # --- verdict confirmation and reversal (D-20) --------------------------------------

    def _settled_case(
        self, principal: Principal, args: Mapping[str, Any], doing: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The case a confirmation or reversal names, with its events, provided it has
        ended with a verdict and is not a calibration case."""
        from .cases import fold

        case = self._readable_case(principal, _str(args, "caseId"))
        if case["status"] in ("running", "waiting"):
            raise Conflict(
                f"case {case['caseId']} is still {case['status']}; only a case that has "
                f"reached its verdict can be {doing}"
            )
        if case.get("calibration"):
            raise Conflict(
                f"case {case['caseId']} is a calibration case: its running totals are "
                f"sandboxed and expire with it, so its verdict is not {doing}"
            )
        events = self.cases.events(case["caseId"])
        if fold(events)["verdict"] is None:
            raise Conflict(f"case {case['caseId']} has no verdict")
        return case, events

    def confirm_case_verdict(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Record that the system of record accepted the verdict. Changes no total: a
        case's deltas are final when its accumulate step applies them."""
        case, events = self._settled_case(principal, args, "confirmed")
        case_id = case["caseId"]
        if any(e["type"] == "verdict_reversed" for e in events):
            raise Conflict(
                f"case {case_id}'s verdict was reversed; it cannot be confirmed"
            )
        try:
            event = self.cases.append_event_once(
                case_id,
                "verdict_confirmed",
                marker="verdictConfirmed",
                actor=principal.actor(),
                verdict_status="confirmed",
                # A reversal that lands between the check above and this write wins.
                unless="verdictReversed",
            )
        except ConcurrentEvent as error:
            raise Conflict(str(error)) from error
        except CaseError as error:
            raise Conflict(
                f"case {case_id}'s verdict was reversed; it cannot be confirmed"
            ) from error
        return {
            "caseId": case_id,
            "status": "confirmed",
            "alreadyConfirmed": event is None,
            "seq": event["seq"] if event else None,
        }

    def reverse_case_verdict(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Take every accumulator entry of a case (all its accumulate visits) off the
        running totals, and record ``verdict_reversed`` with the reason, once."""
        reason = _str(args, "reason", max_len=1000).strip()
        if not reason:
            raise BadRequest("reason is required")
        case, events = self._settled_case(principal, args, "reversed")
        case_id = case["caseId"]
        if any(e["type"] == "verdict_reversed" for e in events):
            return {
                "caseId": case_id,
                "status": "reversed",
                "alreadyReversed": True,
                "totals": [],
                "seq": None,
            }
        targets = _accumulated_totals(events)
        totals = []
        if targets:
            store = self._policy_store()
            for (number, on), names in targets.items():
                try:
                    done = store.reverse(number, on, case_id, sorted(names))
                except PolicyNotFound as error:
                    raise Conflict(
                        f"policy {number} is gone, so the case's totals cannot be reversed"
                    ) from error
                except AccumulatorConflict as error:
                    raise Conflict(f"{error}; try again") from error
                except PolicyError as error:
                    raise BadRequest(str(error)) from error
                if done["reversed"]:
                    totals.append(
                        {
                            "policyNumber": number,
                            "periodStart": done["periodStart"],
                            "reversed": {
                                name: changed["amount"]
                                for name, changed in sorted(done["totals"].items())
                            },
                        }
                    )
        try:
            event = self.cases.append_event_once(
                case_id,
                "verdict_reversed",
                marker="verdictReversed",
                actor=principal.actor(),
                output={"reason": reason, "totals": totals},
                verdict_status="reversed",
            )
        except ConcurrentEvent as error:
            raise Conflict(str(error)) from error
        return {
            "caseId": case_id,
            "status": "reversed",
            "alreadyReversed": event is None,
            "totals": totals,
            "seq": event["seq"] if event else None,
        }

    def list_cases(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        # Without workflowId: every case the caller may read, newest first.
        workflow_id = _str(args, "workflowId", required=False) or None
        status = _str(args, "status", required=False, max_len=16)
        identifier = _str(args, "identifier", required=False, max_len=64)
        value = _str(args, "value", required=False, max_len=256)
        if identifier or value:
            if not (identifier and value):
                raise BadRequest("identifier and value go together")
            try:
                found = self.cases.search(identifier, value)
            except CaseError as error:
                raise BadRequest(str(error)) from error
            cases = [
                c
                for c in found
                if workflow_id is None or c["workflow"].get("id") == workflow_id
            ]
            next_key = None
        else:
            start = _decode_token(principal, "listCases", args.get("nextToken"))
            try:
                cases, next_key = self.cases.list_cases(
                    workflow_id,
                    limit=_int(args, "limit") or 50,
                    start_key=start,
                    status=status,
                )
            except Exception as error:
                building = index_building(error, WF_INDEX if workflow_id else ALL_INDEX)
                if building is None:
                    raise
                raise building from error
        if status:
            cases = [c for c in cases if c["status"] == status]
        cases = _without_test_cases(principal, args, cases)
        return {
            "items": [_case_summary(c) for c in cases],
            "nextToken": _encode_token(principal, "listCases", next_key),
        }

    def search_cases(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            cases = self.cases.search(
                _str(args, "identifier", max_len=64), _str(args, "value", max_len=256)
            )
        except CaseError as error:
            raise BadRequest(str(error)) from error
        workflow_id = _str(args, "workflowId", required=False)
        if workflow_id:
            cases = [c for c in cases if c["workflow"].get("id") == workflow_id]
        cases = _without_test_cases(principal, args, cases)
        return {"items": [_case_summary(c) for c in cases]}

    def list_workflows(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        return {"items": self.definitions.list("workflow")}

    def get_workflow(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind = "ruleSet" if args.get("ruleSetId") else "workflow"
        item_id = _str(args, "ruleSetId" if kind == "ruleSet" else "workflowId")
        try:
            return self.definitions.get(kind, item_id)
        except DefinitionNotFound as error:
            raise NotFound(str(error)) from error

    def get_revision(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind = "ruleSet" if args.get("ruleSetId") else "workflow"
        item_id = _str(args, "ruleSetId" if kind == "ruleSet" else "workflowId")
        try:
            return self.definitions.get_revision(kind, item_id, _int(args, "revision"))
        except DefinitionNotFound as error:
            raise NotFound(str(error)) from error

    def list_rule_sets(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        return {"items": self.definitions.list("ruleSet")}

    def get_rule_set(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        rule_set_id = _str(args, "ruleSetId")
        try:
            return self.definitions.get("ruleSet", rule_set_id)
        except DefinitionNotFound as error:
            raise NotFound(str(error)) from error

    def _service_role_store(self) -> ServiceRoleStore:
        if self.service_roles is None:
            raise UnknownOperation(
                "service-role registration is not available on this stack"
            )
        return self.service_roles

    def approve_feature_service_roles(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        feature_id = _str(args, "featureId", max_len=63)
        try:
            return self._service_role_store().approve_feature(
                feature_id, by=principal.actor()
            )
        except NoPendingRegistration as error:
            raise Conflict(
                f"feature {feature_id} has no pending service-role registration"
            ) from error

    def put_service_principal(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            return self._service_role_store().put_principal(
                _str(args, "roleArn", max_len=2048),
                args.get("roles"),
                by=principal.actor(),
            )
        except ServiceRoleError as error:
            raise BadRequest(str(error)) from error

    def delete_service_principal(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            return self._service_role_store().delete_principal(
                _str(args, "roleArn", max_len=2048)
            )
        except ServiceRoleError as error:
            raise BadRequest(str(error)) from error

    def list_service_principals(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        return {"items": self._service_role_store().list_principals()}

    def _put_draft(
        self, kind: str, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        document = args.get("definition" if kind == "workflow" else "ruleSet")
        if not isinstance(document, Mapping):
            raise BadRequest(
                f"{'definition' if kind == 'workflow' else 'ruleSet'} must be an object"
            )
        source = _str(args, "source", required=False, max_len=16) or (
            "designer" if principal.kind == "service" else "manual"
        )
        if principal.kind == "service" and source != "designer":
            raise BadRequest("a service stores drafts with source designer")
        report = args.get("report") or {}
        if not isinstance(report, Mapping):
            raise BadRequest("report must be an object")
        try:
            return self.definitions.put_draft(
                kind, document, author=principal.actor(), source=source, report=report
            )
        except DefinitionError as error:
            raise BadRequest(str(error)) from error
        except DefinitionConflict as error:
            raise Conflict(str(error)) from error

    def put_workflow_draft(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        return self._put_draft("workflow", principal, args)

    def put_rule_set_draft(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        return self._put_draft("ruleSet", principal, args)

    def _unmet_requirements(
        self, kind: str, item_id: str, revision: int, rev: Mapping[str, Any]
    ) -> tuple[list[str], int]:
        """What a pairing of a workflow's ``requires`` with a rule set lacks, for every
        pairing activating this revision would make live, and how many pairings there
        are.

        A rule set reaches a case through the lookup that binds it, so no definition names
        the rule sets a workflow is used with. The pairings checked are the ones the workflow's
        calibration cases record, through the rule set their fixture policy names: a
        workflow revision is checked against the live revision of each such rule set,
        and a rule set revision against the live revision of each workflow whose
        calibration cases name it."""
        from .models import (
            Requirements,
            RuleSet,
            WorkflowDefinition,
            unmet_requirements,
        )

        calibration = self._calibration()
        pairs: list[tuple[str, int, Requirements, str, int, RuleSet]] = []
        if kind == "workflow":
            requires = WorkflowDefinition.model_validate(rev["definition"]).requires
            if not requires.terms and not requires.decisions:
                return [], 0
            for rule_set_id in sorted(calibration.rule_sets_named(item_id)):
                try:
                    live = self.definitions.get_revision("ruleSet", rule_set_id)
                except DefinitionNotFound:
                    continue  # no rule set, or none approved: a case cannot bind it
                if live["status"] != "approved":
                    continue
                pairs.append(
                    (
                        item_id,
                        revision,
                        requires,
                        rule_set_id,
                        int(live["revision"]),
                        RuleSet.model_validate(live["ruleSet"]),
                    )
                )
        else:
            rule_set = RuleSet.model_validate(rev["ruleSet"])
            for workflow in self.definitions.list("workflow"):
                if not workflow["liveRevision"]:
                    continue
                if item_id not in calibration.rule_sets_named(workflow["id"]):
                    continue
                live = self.definitions.get_revision(
                    "workflow", workflow["id"], int(workflow["liveRevision"])
                )
                requires = WorkflowDefinition.model_validate(
                    live["definition"]
                ).requires
                pairs.append(
                    (
                        workflow["id"],
                        int(workflow["liveRevision"]),
                        requires,
                        item_id,
                        revision,
                        rule_set,
                    )
                )
        return [
            f"rule set {rule_set_id} revision {rule_set_revision} does not meet what "
            f"workflow {workflow_id} revision {workflow_revision} requires: {problem}"
            for (
                workflow_id,
                workflow_revision,
                requires,
                rule_set_id,
                rule_set_revision,
                rule_set,
            ) in pairs
            for problem in unmet_requirements(rule_set, requires)
        ], len(pairs)

    def _draft_revision(
        self, args: Mapping[str, Any], done: str
    ) -> tuple[str, str, int, dict[str, Any]]:
        """(kind, id, revision, the revision) for a request that names a draft. ``done``
        says what is done to it (``compiled``), for the refusal of another status."""
        kind = "ruleSet" if args.get("ruleSetId") else "workflow"
        item_id = _str(args, "ruleSetId" if kind == "ruleSet" else "workflowId")
        revision = _int(args, "revision", required=True) or 0
        try:
            rev = self.definitions.get_revision(kind, item_id, revision)
        except DefinitionNotFound as error:
            raise NotFound(str(error)) from error
        if rev["status"] != "draft":
            raise Conflict(
                f"revision {revision} of {item_id} is {rev['status']}; only a draft is "
                f"{done}"
            )
        return kind, item_id, revision, rev

    def compile_revision(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Check that a draft can run and build what it runs on (D-23), and record the
        result on the revision as ``compiled``. Nothing else changes: no trigger,
        binding or live revision."""
        from .cases import now_iso

        kind, item_id, revision, rev = self._draft_revision(args, "compiled")
        errors, warnings, arn = self._compile(kind, item_id, revision, rev)
        compiled = {
            "status": "error" if errors else "ok",
            "errors": errors,
            "warnings": warnings,
            "at": now_iso(),
            "by": principal.actor(),
        }
        try:
            return self.definitions.record_compile(
                kind,
                item_id,
                revision,
                compiled,
                expected_updated_at=rev["updatedAt"],
                state_machine_arn=arn,
            )
        except DefinitionConflict as error:
            raise Conflict(str(error)) from error

    def _compile(
        self, kind: str, item_id: str, revision: int, rev: Mapping[str, Any]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Optional[str]]:
        """(errors, warnings, state machine ARN) of compiling a draft: its validation
        issues, its DMN models compiled by the decision engine, the template's
        ``requires`` against the pairings calibration cases record (a warning when it
        has none to check), and for a workflow the steps this release cannot run,
        targets and agent models outside the stack, steps no path reaches (Step
        Functions refuses a state no transition reaches) and, when there is no error,
        its state machine."""
        from pydantic import ValidationError

        from ..decision_tables.kie import EngineRefusal
        from .compiler import CompileError
        from .definitions import issues_of, unreachable_steps
        from .models import RuleSet, WorkflowDefinition, unshipped_steps
        from .runtime import StateMachineError

        if kind == "workflow" and self.state_machines is None:
            raise UnknownOperation(
                "compiling a workflow needs the workflow runtime, which this stack "
                "does not have"
            )
        document = rev["definition" if kind == "workflow" else "ruleSet"]
        _, issues = issues_of(kind, document)
        errors: list[dict[str, Any]] = [issue.to_dict() for issue in issues]
        try:
            parsed: Any = (
                WorkflowDefinition if kind == "workflow" else RuleSet
            ).model_validate(document)
        except ValidationError:
            return errors, [], None  # it does not parse, so nothing else can be checked
        key = "models" if kind == "workflow" else "dmn"
        models = getattr(parsed, key)
        if models and self.engine is None:
            raise UnknownOperation(
                "compiling DMN models needs the decision engine, which this stack does "
                "not have"
            )
        if models and not any(issue.code.startswith("dmn.") for issue in issues):
            try:
                self.engine.validate(models)
            except EngineRefusal as refusal:
                said = [f"the decision engine refused the models: {refusal}"] + [
                    " ".join(
                        str(f.get(k) or "") for k in ("model", "code", "detail")
                    ).strip()
                    for f in refusal.findings
                ]
                errors.append(
                    {
                        "path": f"/{key}",
                        "code": f"engine.{refusal.code}",
                        "message": "; ".join(said),
                    }
                )
        unmet, paired = self._unmet_requirements(kind, item_id, revision, rev)
        errors += [{"code": "requires.unmet", "message": message} for message in unmet]
        if kind != "workflow":
            return errors, [], None
        warnings: list[dict[str, Any]] = []
        if not paired and (parsed.requires.terms or parsed.requires.decisions):
            warnings.append(
                {
                    "code": "requires.unchecked",
                    "message": f"workflow {item_id} requires terms or decisions, and no "
                    "calibration case pairs it with a live rule set, so they were not "
                    "checked",
                }
            )
        errors += [
            {
                "code": "step.unshipped",
                "message": f"{reason}, which this release cannot run",
                "stepId": step_id,
            }
            for step_id, reason in unshipped_steps(parsed).items()
        ]
        errors += _outbound_problems(
            parsed, self.state_machines.arn_prefix, self.agent_model_id
        )
        errors += [
            {
                "code": "flow.unreachable",
                "message": f"step {step_id!r} is never reached: no step leads to it",
                "stepId": step_id,
            }
            for step_id in unreachable_steps(document)
        ]
        if errors:
            return errors, warnings, None
        try:
            name, asl = self.state_machines.compile(parsed, item_id, revision)
            arn = self.state_machines.ensure(
                name, asl, {"idp:workflow": item_id, "idp:revision": str(revision)}
            )
        except CompileError as error:
            return [{"code": "machine.compile", "message": str(error)}], warnings, None
        except StateMachineError as error:
            message = f"Step Functions refused the state machine: {error}"
            return [{"code": "machine.refused", "message": message}], warnings, None
        return [], warnings, arn

    def activate_revision(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Make a compiled draft the live revision (D-23): for a workflow, wire its
        triggers and write its bindings; record what it was activated with. It needs a
        compile of the revision without errors and nothing else: no calibration run,
        whatever its source. Cases keep the revision they started on."""
        from .models import WorkflowDefinition

        kind, item_id, revision, rev = self._draft_revision(args, "activated")
        compiled = rev["compiled"]
        if compiled is None:
            raise Conflict(
                f"revision {revision} of {item_id} is not compiled; compile it with "
                "compileRevision first"
            )
        if compiled["status"] != "ok":
            raise Conflict(
                f"revision {revision} of {item_id} did not compile: "
                + "; ".join(error["message"] for error in compiled["errors"][:5])
            )
        if kind == "ruleSet":
            # The live workflows it would serve may have changed since it compiled.
            unmet, _ = self._unmet_requirements(kind, item_id, revision, rev)
            if unmet:
                raise Conflict(
                    f"revision {revision} of {item_id} cannot be activated: "
                    + "; ".join(unmet[:10])
                )
        checks = {
            "compiled": compiled,
            "tests": self._tests_summary(kind, item_id, revision, rev),
        }
        plan = None
        if kind == "workflow":
            definition = WorkflowDefinition.model_validate(rev["definition"])
            plan = self._wire_triggers(item_id, revision, definition)
        try:
            approved = self.definitions.approve(
                kind,
                item_id,
                revision,
                approver=principal.actor(),
                expected_updated_at=rev["updatedAt"],
                checks=checks,
                **(
                    {"approved_bindings": _approved_bindings(rev["definition"])}
                    if kind == "workflow"
                    else {}
                ),
                **(
                    {
                        "triggers": plan.record(),
                        "previous_triggers": plan.previous,
                        "trigger_entries": plan.entries(),
                    }
                    if plan is not None and plan.changes_anything
                    else {}
                ),
            )
        except BaseException as error:
            if plan is not None:
                from .triggers import unwire_created

                unwire_created(plan, self.triggers)
            if isinstance(error, DefinitionConflict):
                raise Conflict(str(error)) from error
            raise
        if plan is not None and plan.changes_anything:
            from .triggers import unwire_dropped

            left = unwire_dropped(plan, self.triggers)
            if left:
                approved["triggerMappingsLeft"] = left
        return approved

    def _tests_summary(
        self, kind: str, item_id: str, revision: int, rev: Mapping[str, Any]
    ) -> dict[str, Any]:
        """The latest calibration run of the revision as it is (started after it last
        changed) that finished and ran the whole set at its current version, or
        ``not run``."""
        store = self._calibration()
        version = store.set_version(kind, item_id)
        for run in store.list_runs(kind, item_id, revision=revision, limit=50):
            if (
                run["status"] != "running"
                and not run["partial"]
                and run["setVersion"] == version
                and run["startedAt"] > str(rev["updatedAt"])
            ):
                return {
                    "status": run["status"],
                    "runId": run["runId"],
                    "setVersion": version,
                    "startedAt": run["startedAt"],
                    "counts": {
                        k: run["counts"][k]
                        for k in ("total", "passed", "failed", "error")
                    },
                }
        return {"status": "not run", "setVersion": version}

    def approve_revision(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Deprecated, for one release: ``compileRevision`` when the draft has no
        compile result, then ``activateRevision``."""
        _, _, _, rev = self._draft_revision(args, "approved")
        if rev["compiled"] is None:
            self.compile_revision(principal, args)
        return self.activate_revision(principal, args)

    def _wire_triggers(self, workflow_id: str, revision: int, definition: Any) -> Any:
        """The trigger plan for activating ``revision``, with the event source mappings
        of its newly claimed queues created. Raises ``Conflict`` when another workflow
        claims a prefix or queue, or a queue cannot be wired; nothing is then left
        wired."""
        from .triggers import TriggerStore, TriggerWiringError, plan_for, wire

        plan = plan_for(
            workflow_id,
            revision,
            definition,
            self.definitions.triggers_of(workflow_id),
        )
        if not plan.changes_anything:
            return plan
        claimed = TriggerStore(self.definitions.table).claimed_by_others(
            workflow_id, sorted(plan.s3), sorted(plan.sqs)
        )
        if claimed:
            raise Conflict(
                "this revision's triggers cannot be approved: " + "; ".join(claimed[:5])
            )
        try:
            wire(plan, self.triggers)
        except TriggerWiringError as error:
            raise Conflict(
                f"this revision's triggers cannot be wired: {error}"
            ) from error
        return plan

    def retire_revision(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind = "ruleSet" if args.get("ruleSetId") else "workflow"
        item_id = _str(args, "ruleSetId" if kind == "ruleSet" else "workflowId")
        revision = _int(args, "revision", required=True) or 0
        try:
            rev = self.definitions.get_revision(kind, item_id, revision)
        except DefinitionNotFound as error:
            raise NotFound(str(error)) from error
        if rev["status"] != "approved":
            raise Conflict(
                f"revision {revision} of {item_id} is {rev['status']}; only an approved "
                "revision is retired"
            )
        plan = None
        if kind == "workflow":
            from .triggers import plan_for

            live = self.definitions.get("workflow", item_id)["liveRevision"]
            if live == revision:
                # The workflow has no live revision afterwards: nothing starts it.
                plan = plan_for(
                    item_id, revision, None, self.definitions.triggers_of(item_id)
                )
        try:
            retired = self.definitions.retire(
                kind,
                item_id,
                revision,
                by=principal.actor(),
                trigger_entries=plan.entries() if plan is not None else None,
            )
        except DefinitionConflict as error:
            raise Conflict(str(error)) from error
        if plan is not None and plan.changes_anything:
            from .triggers import unwire_dropped

            left = unwire_dropped(plan, self.triggers)
            if left:
                retired["triggerMappingsLeft"] = left
        return retired

    def validate_draft(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        from .dmn_guard import describe_models

        if isinstance(args.get("definition"), Mapping):
            kind, document, models_key = "workflow", args["definition"], "models"
        elif isinstance(args.get("ruleSet"), Mapping):
            kind, document, models_key = "ruleSet", args["ruleSet"], "dmn"
        else:
            raise BadRequest("give a definition or a ruleSet")
        issues = validate_document_issues(kind, document)
        models = document.get(models_key)
        readable = (
            {
                k: v
                for k, v in models.items()
                if isinstance(k, str) and isinstance(v, str)
            }
            if isinstance(models, Mapping)
            else {}
        )
        return {
            "problems": [issue.message for issue in issues],
            "issues": [issue.to_dict() for issue in issues],
            "decisionModels": describe_models(readable),
        }

    def _policy_store(self) -> PolicyStore:
        if self.policies is None:
            raise UnknownOperation("the policy service is not available on this stack")
        return self.policies

    def get_policy(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            return self._policy_store().get_policy(
                _str(args, "policyNumber", max_len=64),
                _str(args, "asOf", required=False, max_len=10) or None,
            )
        except PolicyNotFound as error:
            raise NotFound(f"policy {error} not found") from error

    def list_policies(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        start = _decode_token(principal, "listPolicies", args.get("nextToken"))
        items, next_key = self._policy_store().list_policies(
            limit=_int(args, "limit") or 100, start_key=start
        )
        return {
            "items": items,
            "nextToken": _encode_token(principal, "listPolicies", next_key),
        }

    def put_policy(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        record = args.get("policy")
        if not isinstance(record, Mapping):
            raise BadRequest("policy must be an object")
        try:
            return self._policy_store().put_policy(record, by=principal.actor())
        except PolicyError as error:
            raise BadRequest(str(error)) from error

    def get_accumulators(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        names = args.get("names") or []
        if (
            not isinstance(names, list)
            or not names
            or not all(isinstance(n, str) for n in names)
        ):
            raise BadRequest("names must be a non-empty list of accumulator names")
        try:
            read = self._policy_store().read(
                _str(args, "policyNumber", max_len=64),
                _str(args, "on", max_len=10),
                names[:50],
            )
        except PolicyNotFound as error:
            raise NotFound(f"policy {error} not found") from error
        except (PolicyError, AccumulatorConflict) as error:
            raise BadRequest(str(error)) from error
        return {"periodStart": read["periodStart"], "values": read["values"]}

    def evaluate_decision(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        from ..decision_tables.kie import EngineRefusal
        from .dmn_guard import check_models

        models = args.get("models")
        if (
            not isinstance(models, Mapping)
            or not models
            or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in models.items()
            )
        ):
            raise BadRequest("models must map model names to DMN XML text")
        findings = check_models(models)
        if findings:
            raise ModelRefused("; ".join(f.message for f in findings))
        context = args.get("context") or {}
        if not isinstance(context, Mapping):
            raise BadRequest("context must be an object")
        decisions = args.get("decisions") or []
        if not isinstance(decisions, list) or not all(
            isinstance(d, str) for d in decisions
        ):
            raise BadRequest("decisions must be a list of names")
        if self.evaluate is None:
            raise UnknownOperation(
                "evaluateDecision is not available on this stack yet"
            )
        try:
            evaluation = self.evaluate(models, _decimals(context), decisions=decisions)
        except EngineRefusal as error:
            raise ModelRefused(str(error)) from error
        return {
            "decisions": [
                {
                    "name": d.name,
                    "status": d.status,
                    "result": _amounts(d.result),
                    "messages": d.messages,
                }
                for d in evaluation.decisions.values()
            ],
            "trace": _amounts(evaluation.trace),
            "messages": evaluation.messages,
        }

    # --- calibration ----------------------------------------------------------------

    def _calibration(self) -> CalibrationStore:
        return CalibrationStore(self.definitions.table)

    def _calibration_target(self, args: Mapping[str, Any]) -> tuple[str, str]:
        """(kind, id): a rule set when ``ruleSetId`` is given, else a workflow. The
        workflow or rule set must exist."""
        kind = "ruleSet" if args.get("ruleSetId") else "workflow"
        item_id = _str(args, "ruleSetId" if kind == "ruleSet" else "workflowId")
        try:
            self.definitions.get(kind, item_id)
        except DefinitionNotFound as error:
            raise NotFound(f"{kind} {item_id} not found") from error
        return kind, item_id

    def list_calibration_cases(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id = self._calibration_target(args)
        cases, version = self._calibration().list_cases(kind, item_id)
        return {"items": cases, "setVersion": version}

    def put_calibration_case(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id = self._calibration_target(args)
        store = self._calibration()
        try:
            case = store.put_case(kind, item_id, args.get("case"), by=principal.actor())
        except CalibrationError as error:
            raise BadRequest(str(error)) from error
        except CalibrationConflict as error:
            raise Conflict(str(error)) from error
        return {**case, "setVersion": store.set_version(kind, item_id)}

    def update_calibration_case(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id = self._calibration_target(args)
        store = self._calibration()
        try:
            case = store.update_expected(
                kind,
                item_id,
                _str(args, "name"),
                args.get("expected"),
                by=principal.actor(),
            )
        except CalibrationNotFound as error:
            raise NotFound(str(error)) from error
        except CalibrationError as error:
            raise BadRequest(str(error)) from error
        except CalibrationConflict as error:
            raise Conflict(str(error)) from error
        return {**case, "setVersion": store.set_version(kind, item_id)}

    def delete_calibration_case(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id = self._calibration_target(args)
        store = self._calibration()
        name = _str(args, "name")
        try:
            deleted = store.delete_case(kind, item_id, name, by=principal.actor())
        except CalibrationConflict as error:
            raise Conflict(str(error)) from error
        return {
            "name": name,
            "deleted": deleted,
            "setVersion": store.set_version(kind, item_id),
        }

    def list_calibration_set_versions(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id = self._calibration_target(args)
        limit = _int(args, "limit") or 20
        return {
            "items": self._calibration().list_versions(
                kind, item_id, limit=min(limit, 50)
            )
        }

    def diff_calibration_set(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id = self._calibration_target(args)
        old = _int(args, "from", required=True) or 0
        new = _int(args, "to", required=True) or 0
        try:
            return self._calibration().diff(kind, item_id, old, new)
        except CalibrationNotFound as error:
            raise NotFound(str(error)) from error

    def get_calibration_run(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            return self._calibration().get_run(_str(args, "runId", max_len=64))
        except CalibrationNotFound as error:
            raise NotFound(str(error)) from error

    def list_calibration_runs(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind, item_id = self._calibration_target(args)
        limit = _int(args, "limit") or 20
        return {
            "items": self._calibration().list_runs(
                kind, item_id, revision=_int(args, "revision"), limit=min(limit, 50)
            )
        }

    def start_calibration_run(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run a revision against its calibration set. ``cases`` may name a subset of
        the set (a list of names) or carry cases to store first (a list of objects; an
        ``expected`` a person edited is kept). A rule-set run finishes in this request;
        a workflow run starts one test case per calibration case and finishes as they
        reach their verdicts."""
        from .calibration import MAX_CASES, new_run_id
        from .cases import now_iso

        kind, item_id = self._calibration_target(args)
        revision = _int(args, "revision", required=True) or 0
        try:
            rev = self.definitions.get_revision(kind, item_id, revision)
        except DefinitionNotFound as error:
            raise NotFound(str(error)) from error
        if rev["status"] not in ("draft", "approved"):
            raise Conflict(
                f"revision {revision} of {item_id} is {rev['status']}; a calibration "
                "run tests a draft or an approved revision"
            )
        if rev["problems"]:
            raise Conflict(
                f"revision {revision} of {item_id} has problems and cannot run: "
                + "; ".join(rev["problems"][:5])
            )
        store = self._calibration()
        given = args.get("cases")
        names: Optional[list[str]] = None
        if given is not None:
            if not isinstance(given, list) or len(given) > MAX_CASES:
                raise BadRequest(
                    f"cases must be a list of at most {MAX_CASES} names or cases"
                )
            if all(isinstance(c, str) for c in given):
                names = list(dict.fromkeys(given))
            elif all(isinstance(c, Mapping) for c in given):
                names = []
                for case in given:
                    try:
                        stored = store.put_case(
                            kind,
                            item_id,
                            case,
                            by=principal.actor(),
                            keep_edited_expected=True,
                        )
                    except CalibrationError as error:
                        raise BadRequest(str(error)) from error
                    except CalibrationConflict as error:
                        raise Conflict(str(error)) from error
                    names.append(stored["name"])
            else:
                raise BadRequest("cases must be all names or all case objects")
        cases, version = store.list_cases(kind, item_id)
        if names is not None:
            unknown = sorted(set(names) - {c["name"] for c in cases})
            if unknown:
                raise BadRequest(
                    "the calibration set has no case named " + ", ".join(unknown)
                )
            selected = [c for c in cases if c["name"] in set(names)]
        else:
            selected = cases
        if not selected:
            raise BadRequest(
                f"the calibration set of {item_id} has no cases; add one with "
                "putCalibrationCase"
            )
        partial = len(selected) < len(cases)
        if kind == "workflow":
            arn = self._calibration_machine(item_id, revision, rev)
        elif self.engine is None:
            raise UnknownOperation(
                "a rule-set calibration run needs the decision engine, which this "
                "stack does not have"
            )
        run_id = new_run_id()
        store.create_run(
            run_id=run_id,
            kind=kind,
            item_id=item_id,
            revision=revision,
            revision_updated_at=str(rev["updatedAt"]),
            set_version=version,
            cases=selected,
            partial=partial,
            started_by=principal.actor(),
            started_at=now_iso(),
        )
        if kind == "ruleSet":
            self._run_rule_set_cases(store, run_id, rev, selected)
        else:
            for case in selected:
                self._start_calibration_case(
                    store, run_id, item_id, revision, rev, arn, case, principal
                )
        return store.get_run(run_id)

    def _calibration_machine(
        self, workflow_id: str, revision: int, rev: Mapping[str, Any]
    ) -> str:
        """The state machine a workflow calibration run starts its cases on: the
        approved revision's own, or one compiled from the draft (``-d<n>``), created
        or updated to the draft's current text."""
        from .compiler import CompileError
        from .models import WorkflowDefinition, unshipped_steps
        from .runtime import StateMachineError

        if self.state_machines is None:
            raise UnknownOperation(
                "a workflow calibration run needs the workflow runtime, which this "
                "stack does not have"
            )
        definition = WorkflowDefinition.model_validate(rev["definition"])
        unshipped = unshipped_steps(definition)
        if unshipped:
            raise Conflict(
                "this release cannot run "
                + "; ".join(list(unshipped.values())[:5])
                + ", so a calibration run cannot either"
            )
        if rev["status"] == "approved":
            if not rev.get("stateMachineArn"):
                raise Conflict(
                    f"revision {revision} of {workflow_id} has no state machine"
                )
            return str(rev["stateMachineArn"])
        try:
            name, asl = self.state_machines.compile(
                definition, workflow_id, revision, draft=True
            )
            return self.state_machines.ensure(
                name,
                asl,
                {
                    "idp:workflow": workflow_id,
                    "idp:revision": str(revision),
                    "idp:calibration": "draft",
                },
            )
        except CompileError as error:
            raise Conflict(str(error)) from error
        except StateMachineError as error:
            raise Conflict(
                f"Step Functions refused the state machine: {error}"
            ) from error

    def _start_calibration_case(
        self,
        store: CalibrationStore,
        run_id: str,
        workflow_id: str,
        revision: int,
        rev: Mapping[str, Any],
        arn: str,
        case: Mapping[str, Any],
        principal: Principal,
    ) -> None:
        """Start one calibration case: a test case with the run's expiry and the case's
        script, executed on ``arn``. A case that cannot start is recorded as an error."""
        import time

        from .calibration import CASE_TTL_SECONDS, script_item

        name = str(case["name"])
        inputs = case.get("inputs") or {}
        definition = rev["definition"]
        try:
            schema = (definition.get("input") or {}).get("schema")
            if schema:
                _validate_json(inputs, schema, definition.get("schemas") or {})
            identifiers = {
                key: inputs[key]
                for key in definition.get("identifiers") or []
                if inputs.get(key) not in (None, "")
            }
            expires_at = int(time.time()) + CASE_TTL_SECONDS
            started, _ = self.cases.start_case(
                workflow={"id": workflow_id, "revision": revision},
                rule_set=None,
                inputs=inputs,
                identifiers=identifiers,
                started_by=principal.actor(),
                workflow_name=str(definition.get("name") or ""),
                test=True,
                calibration={"runId": run_id, "name": name},
                expires_at=expires_at,
            )
            case_id = started["caseId"]
            # The script first: no step of the case may run without it.
            self.cases.table.put_item(
                Item=script_item(case_id, run_id, case, expires_at)
            )
            store.set_case_id(run_id, name, case_id)
        except (BadRequest, CaseError) as error:
            store.record_result(
                run_id,
                name,
                status="error",
                actual={"verdict": None},
                mismatches=[f"the case could not start: {error}"],
            )
            return
        except Exception as error:  # noqa: BLE001 - one case must not stop the run
            store.record_result(
                run_id,
                name,
                status="error",
                actual={"verdict": None},
                mismatches=[f"the case could not start ({type(error).__name__})"],
            )
            return
        executed = self._execute(started, {"stateMachineArn": arn})
        if executed["status"] == "failed":
            store.record_result(
                run_id,
                name,
                status="error",
                actual={"verdict": None},
                mismatches=["the case's execution could not start"],
            )

    def _run_rule_set_cases(
        self,
        store: CalibrationStore,
        run_id: str,
        rev: Mapping[str, Any],
        cases: list[dict[str, Any]],
    ) -> None:
        from .calibration import compare
        from .models import RuleSet

        rule_set = RuleSet.model_validate(rev["ruleSet"])
        for case in cases:
            try:
                actual, problems = _evaluate_rule_set_case(rule_set, case, self.engine)
            except Exception as error:  # noqa: BLE001 - one case must not stop the run
                store.record_result(
                    run_id,
                    case["name"],
                    status="error",
                    actual={"verdict": None},
                    mismatches=[
                        f"the case could not be evaluated ({type(error).__name__})"
                    ],
                )
                continue
            mismatches = problems + compare(case["expected"], actual)
            store.record_result(
                run_id,
                case["name"],
                status="error" if problems else ("failed" if mismatches else "passed"),
                actual=actual,
                mismatches=mismatches,
            )

    # --- human tasks --------------------------------------------------------------

    def _task_store(self) -> TaskStore:
        if self.tasks is None:
            raise UnknownOperation("human tasks are not available on this stack")
        return self.tasks

    def _visible_task(self, principal: Principal, args: Mapping[str, Any]) -> dict:
        """The task a caller names, if they may see it. Every caller the task
        operations admit (Admin, Author, Reviewer) sees every workflow queue's tasks:
        workflow queues have no membership of their own (docs/workflows-design.md).
        Not found and not visible answer alike."""
        value = _str(args, "taskId", max_len=300)
        try:
            return self._task_store().get(value)
        except TaskNotFound as error:
            raise NotFound("task not found") from error

    @staticmethod
    def _holder(task: Mapping[str, Any]) -> str:
        return str((task.get("claimedBy") or {}).get("id") or "")

    def list_tasks(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        status = _str(args, "status", required=False, max_len=16)
        if status and status not in TASK_STATUSES:
            raise BadRequest(f"status must be one of {', '.join(TASK_STATUSES)}")
        queue = _str(args, "queue", required=False, max_len=64)
        mine = args.get("mine")
        if mine is not None and not isinstance(mine, bool):
            raise BadRequest("mine must be true or false")
        start = _decode_token(principal, "listTasks", args.get("nextToken"))
        try:
            items, position = self._task_store().list(
                statuses=(status,) if status else LIVE_STATUSES,
                queue=queue,
                claimed_by=principal.id if mine else "",
                limit=_int(args, "limit") or 50,
                start=start,
            )
        except Exception as error:
            building = index_building(error, TASK_INDEX)
            if building is None:
                raise
            raise building from error
        return {
            "items": [task_view(task) for task in items],
            "nextToken": _encode_token(principal, "listTasks", position),
        }

    def get_task(self, principal: Principal, args: Mapping[str, Any]) -> dict[str, Any]:
        return task_view(self._visible_task(principal, args))

    def claim_task(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        task = self._visible_task(principal, args)
        holder = self._holder(task)
        if task["status"] == "claimed" and holder == principal.id:
            return task_view(task)
        if task["status"] == "claimed" and ADMIN not in principal.groups:
            raise Conflict("another person has claimed this task")
        if task["status"] not in LIVE_STATUSES:
            raise Conflict(f"the task is {task['status']}")
        who = {"kind": "user", "id": principal.id, "email": principal.email}
        try:
            return task_view(self._task_store().claim(task, who))
        except TaskConflict as error:
            raise Conflict(str(error)) from error

    def release_task(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        task = self._visible_task(principal, args)
        if task["status"] != "claimed":
            raise Conflict(f"the task is {task['status']}, not claimed")
        if self._holder(task) != principal.id and ADMIN not in principal.groups:
            raise Unauthorized(
                "Unauthorized: only the person holding a task, or an Admin, releases it"
            )
        try:
            return task_view(self._task_store().release(task))
        except TaskConflict as error:
            raise Conflict(str(error)) from error

    def answer_task(
        self, principal: Principal, args: Mapping[str, Any]
    ) -> dict[str, Any]:
        from ..review_queues.exceptions import ReviewValidationError
        from ..review_queues.questionnaire import Questionnaire, check_answers
        from ..review_queues.results import (
            CHANNELS,
            DEFAULT_CHANNEL,
            build_result,
            result_json,
        )
        from .cases import now_iso
        from .steps import storable

        if principal.kind != "user" or not principal.email:
            # The host's PERSON_REQUIRED rule: a result comes from a signed-in person.
            raise Unauthorized(
                "Unauthorized: PERSON_REQUIRED: only a signed-in person can answer a task"
            )
        task = self._visible_task(principal, args)
        if task["status"] not in LIVE_STATUSES:
            raise Conflict(f"the task is {task['status']}")
        holder = self._holder(task)
        if task["status"] == "claimed" and holder != principal.id:
            raise Conflict(
                "another person holds this task; an Admin claims it before answering"
            )
        if task["status"] == "open" and ADMIN not in principal.groups:
            raise Conflict("claim the task before answering it")
        channel = _str(args, "channel", required=False, max_len=16) or DEFAULT_CHANNEL
        if channel not in CHANNELS:
            raise BadRequest(f"channel must be one of {', '.join(CHANNELS)}")
        questionnaire = Questionnaire.model_validate(task["questionnaire"])
        try:
            answers = check_answers(questionnaire, args.get("answers"), mode="submit")
        except ReviewValidationError as error:
            raise BadRequest(str(error)) from error
        drafts = args.get("drafts") or {}
        allowed = editable_drafts(task.get("content") or [])
        if not isinstance(drafts, Mapping) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in drafts.items()
        ):
            raise BadRequest("drafts must map draft names to text")
        unknown = sorted(set(drafts) - allowed)
        if unknown:
            raise BadRequest(
                "drafts names no editable draft of this task: " + ", ".join(unknown)
            )
        if any(len(v) > MAX_DRAFT_CHARS for v in drafts.values()):
            raise BadRequest(f"a draft is longer than {MAX_DRAFT_CHARS} characters")
        answered_at = now_iso()
        result = build_result(
            queue=task["queue"],
            cycle_id=task["taskId"],
            content=task.get("content") or [],
            questionnaire=questionnaire,
            outcome="complete",
            user=principal.email,
            via=channel,
            submitted_at=answered_at,
            answers=answers,
        )
        try:
            result_json(result)
        except ReviewValidationError as error:
            raise BadRequest(str(error)) from error
        output = {
            "answers": answers,
            "answeredBy": {
                "kind": "user",
                "id": principal.id,
                "email": principal.email,
            },
            "answeredAt": answered_at,
            "questionnaireVersion": questionnaire.version,
            "drafts": dict(drafts),
        }
        store = self._task_store()
        previous = task["status"]
        try:
            answered = store.answer(task, result, output)
        except TaskConflict as error:
            raise Conflict(str(error)) from error
        token = store.token(task["caseId"], task["stepId"], int(task["seq"]))
        if not token:
            store.expire_answered(answered, reason="the task has no live token")
            raise Conflict("the task can no longer be answered")
        self.cases.set_status(task["caseId"], "running", waitingOn=None)
        try:
            self._send_task_success(token, output)
        except _TaskGone as error:
            store.expire_answered(answered, reason=str(error))
            self._task_metric(task, "TasksExpired", 1)
            self.cases.append_event(
                task["caseId"],
                "task_expired",
                actor=principal.actor(),
                step_id=task["stepId"],
                title=task.get("title") or "",
                output={"taskId": task["taskId"], "reason": str(error)},
            )
            raise Conflict(
                "the task expired before it was answered; the case has moved on"
            ) from error
        except Exception:
            store.reopen(answered, previous)
            self.cases.set_status(
                task["caseId"], "waiting", waitingOn=waiting_on_task(task)
            )
            raise
        self.cases.append_event(
            task["caseId"],
            "task_answered",
            actor=principal.actor(),
            step_id=task["stepId"],
            title=task.get("title") or "",
            output=storable(
                {
                    "taskId": task["taskId"],
                    "answers": answers,
                    "answeredBy": output["answeredBy"],
                    "answeredAt": answered_at,
                    "questionnaire": {
                        "id": questionnaire.id,
                        "version": questionnaire.version,
                    },
                    "drafts": dict(drafts),
                }
            ),
        )
        waited = seconds_between(task.get("createdAt"), answered_at)
        if waited is not None:
            self._task_metric(task, "TaskWaitSeconds", waited)
        return task_view(answered)

    def _task_metric(self, task: Mapping[str, Any], name: str, value: float) -> None:
        """A metric of a task's workflow and task type. A calibration case creates no
        tasks, so every task here is a production (or test) case's."""
        self.metrics.case_metric(
            {"workflow": task.get("workflow") or {}},
            name,
            value,
            TaskType=str(task.get("taskType") or ""),
        )

    def _send_task_success(self, token: str, output: Mapping[str, Any]) -> None:
        if self.task_callbacks is None:
            raise UnknownOperation(
                "answering a task needs the workflow runtime, which this stack does "
                "not have"
            )
        from botocore.exceptions import ClientError

        try:
            self.task_callbacks.send_task_success(
                taskToken=token,
                output=json.dumps(
                    {"status": "ok", "output": dict(output)}, separators=(",", ":")
                ),
            )
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "")
            if code in ("TaskTimedOut", "TaskDoesNotExist", "InvalidToken"):
                raise _TaskGone(f"Step Functions answered {code}") from error
            raise


class _TaskGone(Exception):
    """The execution no longer waits for this task (it timed out or ended)."""


#: The decision input a rule set's parameters reach a DMN model under, as a decision
#: step passes them (``'Parameters': $context.policy.terms``).
PARAMETERS_INPUT = "Parameters"


def _evaluate_rule_set_case(
    rule_set: Any, case: Mapping[str, Any], engine: Any
) -> tuple[dict[str, Any], list[str]]:
    """Evaluate one rule-set case: ``(actual, problems)``. ``facts`` are the model's
    input data by name, with amounts as decimal text; the verdict is the result of the
    decision ``outputs.verdict`` names (``Outcome`` by default), required as a decision
    step requires its outputs, so a missing input gives ``info_not_found``. A model the
    engine refuses refers, as in a decision step, and is a problem: no rule of it ran.

    The case has no policy lookup, so ``facts.Parameters`` is filled from the revision
    under test (``steps.rule_set_parameters``; a lookup reads the case's ``policy`` first
    and falls back to its default, as at runtime). A parameter the facts give wins, so a
    case can test a value of its own. What was filled is recorded in
    ``actual.parametersFilled``."""
    from .calibration import (
        DEFAULT_AMOUNT_DECISION,
        DEFAULT_VERDICT_DECISION,
        json_text,
        rule_hits,
    )
    from .decision import evaluate_decision_step
    from .steps import StepRefusal, engine_values, rule_set_parameters, wire

    models = dict(rule_set.dmn)
    model = str(case.get("model") or "")
    if not model:
        if len(models) != 1:
            return {"verdict": None}, [
                "the rule set has several models; the case must name one in model"
            ]
        model = next(iter(models))
    if model not in models:
        return {"verdict": None}, [f"the rule set has no model {model!r}"]
    outputs = case.get("outputs") or {}
    verdict_name = str(outputs.get("verdict") or DEFAULT_VERDICT_DECISION)
    amount_name = str(outputs.get("amount") or DEFAULT_AMOUNT_DECISION)
    facts = dict(case.get("facts") or {})
    given = facts.get(PARAMETERS_INPUT)
    filled: dict[str, Any] = {}
    try:
        if given is None or isinstance(given, Mapping):
            policy = case.get("policy")
            defaults = rule_set_parameters(
                rule_set, policy if isinstance(policy, Mapping) else None
            )
            filled = {k: v for k, v in defaults.items() if k not in (given or {})}
        if filled:
            facts[PARAMETERS_INPUT] = {
                **{k: v["value"] for k, v in filled.items()},
                **(given or {}),
            }
        inputs = engine_values(facts, "facts")
    except StepRefusal as refusal:
        return {"verdict": None}, [refusal.reason]
    outcome = evaluate_decision_step(
        models=models,
        inputs=inputs,
        required=[verdict_name],
        model_name=model,
        model_ref=f"ruleset:{model}",
        engine=engine,
    )
    results = wire(outcome.outputs)
    hits = rule_hits(outcome.event.get("decisions"))
    if outcome.status == "ok":
        verdict = results.get(verdict_name)
        amount = results.get(amount_name)
        actual = {
            "verdict": verdict if isinstance(verdict, str) else json_text(verdict),
            "amount": None if amount is None else str(amount),
            "missing": [],
            "ruleHits": hits,
        }
    else:
        actual = {
            "verdict": outcome.status,
            "amount": None,
            "missing": [m["item"] for m in outcome.missing],
            "ruleHits": hits,
        }
        if outcome.status == "refer":
            actual["reason"] = outcome.reason
    if filled:
        actual["parametersFilled"] = filled
    return actual, [outcome.reason] if outcome.event.get("error") else []


def _decimals(value: Any) -> Any:
    """Decimal text in a decision context becomes a Decimal; floats are refused."""
    from decimal import Decimal, InvalidOperation

    if isinstance(value, float):
        raise BadRequest(
            "send amounts as decimal text, not as JSON numbers with a fraction"
        )
    if isinstance(value, str) and re.fullmatch(r"-?\d+(\.\d+)?", value):
        try:
            return Decimal(value)
        except InvalidOperation:  # pragma: no cover - the pattern admits only decimals
            return value
    if isinstance(value, Mapping):
        return {k: _decimals(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decimals(v) for v in value]
    return value


def _amounts(value: Any) -> Any:
    """Decimals out as decimal text, so no client turns an amount into a float."""
    from decimal import Decimal

    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, Mapping):
        return {k: _amounts(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_amounts(v) for v in value]
    return value


def _validate_json(
    instance: Any, schema: Mapping[str, Any], resources: Mapping[str, Any]
) -> None:
    try:
        import jsonschema
    except ImportError as error:  # pragma: no cover - a deployment dependency
        raise BadRequest(
            "the stack cannot validate inputs: jsonschema is not installed"
        ) from error
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(instance), key=lambda e: list(e.path))
    if errors:
        raise BadRequest(
            "inputs do not match the workflow's input schema: "
            + "; ".join(
                f"{'/'.join(str(p) for p in e.path) or '(inputs)'}: {e.message}"
                for e in errors[:5]
            )
        )


def _case_summary(case: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "caseId": case["caseId"],
        "workflow": case["workflow"],
        "ruleSet": case.get("ruleSet"),
        "status": case["status"],
        "identifiers": case.get("identifiers") or {},
        "startedAt": case.get("startedAt", ""),
        "closedAt": case.get("closedAt"),
        "test": bool(case.get("test")),
        "verdict": case.get("verdict"),
        "waitingOn": case.get("waitingOn"),
        "executionArn": case.get("executionArn"),
    }


def _accumulated_totals(
    events: list[dict[str, Any]],
) -> dict[tuple[str, str], set[str]]:
    """Where a case's accumulate steps wrote: ``(policyNumber, on)`` to the names of
    their deltas. An ``accumulator_applied`` event recorded before it named its policy
    takes the accumulator lookup before it, which is what that step applied to. Every
    event counts, ``applied`` or not: a retried invoke records ``applied: false`` for a
    write its first attempt made."""
    out: dict[tuple[str, str], set[str]] = {}
    last: Optional[Mapping[str, Any]] = None
    for event in events:
        data = event.get("output") or {}
        if (
            event["type"] == "lookup_result"
            and data.get("service") == "accumulator"
            and data.get("found")
        ):
            last = data
        elif event["type"] == "accumulator_applied":
            where = data if data.get("policyNumber") else last
            if not where or not where.get("policyNumber") or not where.get("on"):
                continue
            names = set((data.get("deltas") or {}).keys())
            if names:
                out.setdefault(
                    (str(where["policyNumber"]), str(where["on"])), set()
                ).update(names)
    return out


def build_operations() -> dict[str, Operation]:
    """Every operation the contract names, with its groups, service roles and handler."""
    ops = [
        Operation(
            "listWorkflows", PEOPLE_ALL, frozenset({"designer"}), Api.list_workflows
        ),
        Operation("getWorkflow", PEOPLE_ALL, frozenset({"designer"}), Api.get_workflow),
        Operation(
            "getWorkflowRevision", PEOPLE_ALL, frozenset({"designer"}), Api.get_revision
        ),
        Operation(
            "listRuleSets", PEOPLE_ALL, frozenset({"designer"}), Api.list_rule_sets
        ),
        Operation("getRuleSet", PEOPLE_ALL, frozenset({"designer"}), Api.get_rule_set),
        Operation(
            "putWorkflowDraft",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.put_workflow_draft,
        ),
        Operation(
            "putRuleSetDraft",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.put_rule_set_draft,
        ),
        Operation(
            "validateDraft", PEOPLE_WRITE, frozenset({"designer"}), Api.validate_draft
        ),
        Operation(
            "compileRevision",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.compile_revision,
        ),
        Operation(
            "activateRevision",
            frozenset({ADMIN}),
            handler=Api.activate_revision,
            people_only=True,
        ),
        # Deprecated for one release: compileRevision when needed, then activateRevision.
        Operation(
            "approveRevision",
            frozenset({ADMIN}),
            handler=Api.approve_revision,
            people_only=True,
        ),
        Operation(
            "retireRevision",
            frozenset({ADMIN}),
            handler=Api.retire_revision,
            people_only=True,
        ),
        Operation(
            "startCase", PEOPLE_WRITE, frozenset({"case-starter"}), Api.start_case
        ),
        Operation(
            "getCase",
            PEOPLE_ALL,
            frozenset({"case-starter", "verdict-confirmer"}),
            Api.get_case,
        ),
        Operation(
            "getCaseState", PEOPLE_ALL, frozenset({"case-starter"}), Api.get_case_state
        ),
        Operation("listCases", PEOPLE_ALL, frozenset(), Api.list_cases),
        Operation("searchCases", PEOPLE_ALL, frozenset(), Api.search_cases),
        Operation(
            "confirmCaseVerdict",
            frozenset({ADMIN}),
            frozenset({"verdict-confirmer"}),
            Api.confirm_case_verdict,
        ),
        # Reversing changes running totals other cases read: an Admin decides it, and
        # no service role may (D-20).
        Operation(
            "reverseCaseVerdict",
            frozenset({ADMIN}),
            handler=Api.reverse_case_verdict,
            people_only=True,
        ),
        Operation(
            "evaluateDecision",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.evaluate_decision,
        ),
        Operation(
            "getPolicy",
            PEOPLE_ALL,
            frozenset({"designer", "policy-librarian"}),
            Api.get_policy,
        ),
        Operation(
            "listPolicies",
            PEOPLE_ALL,
            frozenset({"designer", "policy-librarian"}),
            Api.list_policies,
        ),
        Operation(
            "putPolicy", PEOPLE_WRITE, frozenset({"policy-librarian"}), Api.put_policy
        ),
        Operation(
            "getAccumulators",
            PEOPLE_ALL,
            frozenset({"designer", "policy-librarian"}),
            Api.get_accumulators,
        ),
        Operation(
            "listTasks",
            frozenset({ADMIN, AUTHOR, "Reviewer"}),
            handler=Api.list_tasks,
            people_only=True,
        ),
        Operation(
            "getTask",
            frozenset({ADMIN, AUTHOR, "Reviewer"}),
            handler=Api.get_task,
            people_only=True,
        ),
        Operation(
            "claimTask",
            frozenset({ADMIN, "Reviewer"}),
            handler=Api.claim_task,
            people_only=True,
        ),
        Operation(
            "releaseTask",
            frozenset({ADMIN, "Reviewer"}),
            handler=Api.release_task,
            people_only=True,
        ),
        Operation(
            "answerTask",
            frozenset({ADMIN, "Reviewer"}),
            handler=Api.answer_task,
            people_only=True,
        ),
        Operation(
            "startCalibrationRun",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.start_calibration_run,
        ),
        Operation(
            "getCalibrationRun",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.get_calibration_run,
        ),
        Operation(
            "listCalibrationRuns",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.list_calibration_runs,
        ),
        Operation(
            "listCalibrationCases",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.list_calibration_cases,
        ),
        Operation(
            "putCalibrationCase",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.put_calibration_case,
        ),
        Operation(
            "updateCalibrationCase",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.update_calibration_case,
        ),
        Operation(
            "deleteCalibrationCase",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.delete_calibration_case,
        ),
        Operation(
            "listCalibrationSetVersions",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.list_calibration_set_versions,
        ),
        Operation(
            "diffCalibrationSet",
            PEOPLE_WRITE,
            frozenset({"designer"}),
            Api.diff_calibration_set,
        ),
        Operation(
            "approveFeatureServiceRoles",
            frozenset({ADMIN}),
            handler=Api.approve_feature_service_roles,
            people_only=True,
        ),
        Operation(
            "putServicePrincipal",
            frozenset({ADMIN}),
            handler=Api.put_service_principal,
            people_only=True,
        ),
        Operation(
            "deleteServicePrincipal",
            frozenset({ADMIN}),
            handler=Api.delete_service_principal,
            people_only=True,
        ),
        Operation(
            "listServicePrincipals",
            frozenset({ADMIN}),
            handler=Api.list_service_principals,
            people_only=True,
        ),
    ]
    return {op.name: op for op in ops}


def error_body(error: WorkflowApiError) -> dict[str, Any]:
    return {"errors": [{"errorType": error.error_type, "message": str(error)}]}


def map_store_error(error: Exception) -> WorkflowApiError:
    """A store exception as the API error it means."""
    if isinstance(error, WorkflowApiError):
        return error
    if isinstance(error, (CaseNotFound, DefinitionNotFound)):
        return NotFound(str(error))
    if isinstance(error, DefinitionConflict):
        return Conflict(str(error))
    if isinstance(error, PolicyNotFound):
        return NotFound(str(error))
    if isinstance(error, TaskNotFound):
        return NotFound("task not found")
    if isinstance(error, TaskConflict):
        return Conflict(str(error))
    if isinstance(error, NoPendingRegistration):
        return Conflict(f"feature {error} has no pending service-role registration")
    if isinstance(error, ServiceRoleError):
        return BadRequest(str(error))
    if isinstance(error, CalibrationNotFound):
        return NotFound(str(error))
    if isinstance(error, CalibrationConflict):
        return Conflict(str(error))
    if isinstance(error, (CaseError, DefinitionError, PolicyError, CalibrationError)):
        return BadRequest(str(error))
    raise error


def _outbound_problems(
    definition: Any, arn_prefix: str, agent_model_id: str
) -> list[dict[str, Any]]:
    """Why a revision's action targets or agent models stop it compiling: a queue
    outside this stack's account or Region, or a model the step function's role may
    not invoke (``actions``, ``agent_steps``)."""
    from .actions import binding_problems
    from .models import AgentStep, _walk

    problems: list[dict[str, Any]] = [
        {"code": "binding.outside_stack", "message": message}
        for message in binding_problems(definition, arn_prefix=arn_prefix)
    ]
    if agent_model_id:
        for step in _walk(definition.steps):
            if (
                isinstance(step, AgentStep)
                and step.model
                and step.model != agent_model_id
            ):
                problems.append(
                    {
                        "code": "agent.model",
                        "message": f"agent step {step.id!r} names model "
                        f"{step.model!r}; this stack's agent steps may use only "
                        f"{agent_model_id!r} (WorkflowsAgentModelId)",
                        "stepId": step.id,
                    }
                )
    return problems


def _approved_bindings(document: Mapping[str, Any]) -> dict[str, Any]:
    from .actions import approved_bindings
    from .models import WorkflowDefinition

    return approved_bindings(WorkflowDefinition.model_validate(document))


def sees_test_cases(principal: Principal) -> bool:
    """Whether the caller may see test cases (``test: true``, which includes every
    calibration case): a person in Admin or Author. A Viewer, a Reviewer, and anyone
    holding those with other groups do not, and neither does a service role."""
    return principal.kind == "user" and bool(principal.groups & TEST_CASE_GROUPS)


def _without_test_cases(
    principal: Principal, args: Mapping[str, Any], cases: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """A listing holds test cases only when the caller asks (``includeTest: true``)
    and may see them; otherwise they are left out, so a listing shows real work."""
    if args.get("includeTest") is True and sees_test_cases(principal):
        return cases
    return [c for c in cases if not c["test"]]
