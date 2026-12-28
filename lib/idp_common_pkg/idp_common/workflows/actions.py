# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``action`` steps: send a message to a target the approved revision binds (SPEC 6.7).

A definition names its targets in a top-level ``bindings`` map, and an action step names
one as ``target``. Three things stand between a definition and a send, so a draft cannot
send anywhere:

* **Approval** checks every binding (an SQS queue in this stack's account and Region;
  ``https`` bindings are not sent to in this release) and writes the revision's
  ``approvedBindings``, ``{targetId: {kind, arn}}``, in the same transaction that makes
  it approved. An approved revision is never changed again.
* **The step function** sends only to a target whose binding in the case's revision
  equals the stored ``approvedBindings`` entry, on a revision that is approved (or
  retired, for the cases already running on it). Anything else refers the case.
* **IAM** allows ``sqs:SendMessage`` only on queues in the stack's account and Region
  that carry the tag ``idp:workflow-target = true``, which the queue's owner sets.

The message body is the step's evaluated ``payload`` (validated against its
``payloadSchema`` when it has one) inside an envelope::

    {"caseId", "stepId", "workflow": {"id", "revision"},
     "idempotencyKey": "<caseId>:<stepId>:<visit>", "payload": ...}

Delivery is at least once. ``visit`` counts the step's sends in the case, so a retried
invoke of the same state (same ``enteredTime``) reuses the key, and returns the send it
already recorded instead of sending again; a definition that loops back to the step gets
a new key. A FIFO queue also gets ``MessageGroupId`` (the case id) and
``MessageDeduplicationId`` (a hash of the key). A test case sends nothing: its message is
recorded as captured, the capture sink SPEC section 9 describes. A calibration case is a
test case, and is the one case an action step runs on a draft revision: its target must
still be bound, and its message is captured.

``action_sent`` records ``{target, kind, messageId, idempotencyKey, payloadSha256,
payloadBytes}`` and the payload itself when it is at most 64 KB. Nothing here logs a
payload.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Payloads at most this size (compact UTF-8 JSON) are kept in the ``action_sent`` event.
MAX_RECORDED_PAYLOAD_BYTES = 64 * 1024
#: The largest SQS message body sent.
MAX_SQS_MESSAGE_BYTES = 256 * 1024
#: The tag a queue carries to be a workflow target; the step function's role is
#: conditioned on it.
TARGET_TAG = "idp:workflow-target"


class ActionDeliveryFailed(RuntimeError):
    """The target refused the message after the client's retries. Raised so the step's
    error task records an ``error`` event and refers the case."""


def _arn_parts(arn: str) -> dict[str, str]:
    parts = arn.split(":", 5)
    if len(parts) < 6:
        return {}
    return {
        "partition": parts[1],
        "service": parts[2],
        "region": parts[3],
        "account": parts[4],
        "resource": parts[5],
    }


def approved_bindings(definition: Any) -> dict[str, dict[str, str]]:
    """``{targetId: {kind, arn}}`` for every binding of a definition."""
    from .models import binding_arn

    return {
        target: {"kind": binding.kind, "arn": binding_arn(binding)}
        for target, binding in sorted(definition.bindings.items())
    }


def binding_problems(definition: Any, *, arn_prefix: str = "") -> list[str]:
    """Why approval refuses a definition's bindings. ``arn_prefix`` is the stack's state
    machine ARN prefix (``arn:<partition>:states:<region>:<account>:stateMachine:``),
    which gives the partition, Region and account a queue must be in."""
    from .models import SqsBinding

    stack = _arn_parts(arn_prefix) if arn_prefix else {}
    problems = []
    for target, binding in sorted(definition.bindings.items()):
        if not isinstance(binding, SqsBinding):
            continue
        queue = _arn_parts(binding.queue_arn)
        for field in ("partition", "region", "account"):
            if stack.get(field) and queue.get(field) != stack[field]:
                problems.append(
                    f"binding {target!r} names a queue in {field} "
                    f"{queue.get(field)!r}; this stack sends only to queues in its own "
                    f"{field}"
                )
    return problems


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else format(value, "f")
    raise TypeError(f"{type(value).__name__} is not JSON")


def _compact(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), default=_json_default
    )


def schema_paths(schema: Mapping[str, Any], instance: Any) -> list[str]:
    """Where ``instance`` fails ``schema``, as ``<path>: <keyword>`` with no values."""
    from jsonschema import Draft202012Validator

    errors = sorted(
        Draft202012Validator(schema).iter_errors(instance),
        key=lambda e: list(map(str, e.absolute_path)),
    )
    return [f"{error.json_path}: {error.validator}" for error in errors[:10]]


@dataclass
class ActionSender:
    """Sends an action's message. ``sqs`` is a boto3 SQS client of the stack's Region,
    with the standard retry mode (throttling is retried by the client)."""

    sqs: Any

    def send_sqs(self, queue_arn: str, body: str, key: str, group: str) -> str:
        from botocore.exceptions import ClientError

        parts = _arn_parts(queue_arn)
        name = parts["resource"]
        endpoint = str(self.sqs.meta.endpoint_url).rstrip("/")
        request: dict[str, Any] = {
            "QueueUrl": f"{endpoint}/{parts['account']}/{name}",
            "MessageBody": body,
        }
        if name.endswith(".fifo"):
            request["MessageGroupId"] = group
            request["MessageDeduplicationId"] = hashlib.sha256(key.encode()).hexdigest()
        try:
            return str(self.sqs.send_message(**request)["MessageId"])
        except ClientError as error:
            from ..utils.transient_errors import is_transient_error

            if is_transient_error(error):
                # Throttling that outlasted the client's retries: the function
                # re-raises it as TransientError, which the task retries.
                raise
            code = str(error.response.get("Error", {}).get("Code") or "ClientError")
            raise ActionDeliveryFailed(
                f"the queue refused the message ({code})"
            ) from error


def _model_step(runner: Any, case: Mapping[str, Any], step_id: str):
    from .models import ActionStep, WorkflowDefinition, _walk

    workflow = case["workflow"]
    rev = runner._revision("workflow", workflow["id"], int(workflow["revision"]))
    definition = WorkflowDefinition.model_validate(rev["definition"])
    model = next((s for s in _walk(definition.steps) if s.id == step_id), None)
    if not isinstance(model, ActionStep):
        raise _refusal(f"{step_id} is not an action step of the revision")
    return rev, definition, model


class OutboundRefused(Exception):
    """An action or agent step cannot do its work as given. ``steps`` turns it into a
    ``StepRefusal``, so the case refers with the reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


#: The actor of the events these steps record, as ``steps.SYSTEM``.
SYSTEM = {"kind": "system", "id": "workflow-runtime"}


def storable(value: Any) -> Any:
    """A JSONata value as the case store accepts it: a binary float becomes the Decimal
    of its shortest representation, as ``steps.storable`` does."""
    from .tasks import _storable

    return _storable(value)


def _refusal(reason: str) -> Exception:
    return OutboundRefused(reason)


def check_target(
    rev: Mapping[str, Any], definition: Any, target: str, *, capture_only: bool = False
) -> Any:
    """The binding an action may send to, or a refusal: the revision must be approved
    (or retired, for cases already running on it) and the target's binding must equal
    the allowlist approval stored. With ``capture_only`` (a calibration case, whose
    message is never sent) a bound target of any revision is enough."""
    from .models import binding_arn

    binding = definition.bindings.get(target)
    if capture_only:
        if binding is None:
            raise _refusal(f"target {target!r} is not bound by the revision")
        return binding
    stored = (rev.get("approvedBindings") or {}).get(target)
    if rev.get("status") not in ("approved", "retired") or binding is None:
        raise _refusal(
            f"target {target!r} is not bound by an approved revision; a draft sends "
            "nowhere"
        )
    if stored != {"kind": binding.kind, "arn": binding_arn(binding)}:
        raise _refusal(f"target {target!r} is not in the revision's approved bindings")
    if binding.kind != "sqs":
        raise _refusal(f"{binding.kind} targets are not sent to in this release")
    return binding


def run_action_step(
    runner: Any,
    case: Mapping[str, Any],
    step_id: str,
    step: Mapping[str, Any],
    args: Any,
) -> dict[str, Any]:
    """The ``action`` kind of ``StepRunner``."""
    case_id = str(case["caseId"])
    rev, definition, model = _model_step(runner, case, step_id)
    calibration = bool(case.get("calibration"))
    binding = check_target(rev, definition, model.target, capture_only=calibration)
    if not isinstance(args, Mapping):
        raise _refusal(f"the arguments of {step_id} are not an object")
    payload = args.get("payload")
    entered = str(args.get("enteredTime") or "")
    if model.payload_schema is not None:
        from .models import _resolve_schema

        schema = _resolve_schema(definition, model.payload_schema)
        if schema is not None:
            failures = schema_paths(schema, payload)
            if failures:
                raise _refusal(
                    f"the payload of {step_id} does not match its payloadSchema ("
                    + "; ".join(failures)
                    + ")"
                )
    sent = [
        e
        for e in runner.cases.events(case_id)
        if e["type"] == "action_sent" and e.get("stepId") == step_id
    ]
    for earlier in sent:
        data = earlier.get("output") or {}
        if entered and data.get("enteredTime") == entered:
            # A retried invoke of a state that already sent: send nothing again.
            return {"status": "ok", "output": _result(data)}
    visit = 1 + len({(e.get("output") or {}).get("enteredTime") for e in sent})
    key = f"{case_id}:{step_id}:{visit}"
    workflow = case.get("workflow") or {}
    message = {
        "caseId": case_id,
        "stepId": step_id,
        "workflow": {
            "id": str(workflow.get("id") or ""),
            "revision": int(workflow.get("revision") or 0),
        },
        "idempotencyKey": key,
        "payload": payload,
    }
    body = _compact(message)
    size = len(body.encode())
    if size > MAX_SQS_MESSAGE_BYTES:
        raise _refusal(
            f"the message of {step_id} is {size} bytes; at most "
            f"{MAX_SQS_MESSAGE_BYTES} are sent"
        )
    payload_text = _compact(payload)
    payload_bytes = len(payload_text.encode())
    captured = bool(case.get("test")) or calibration
    message_id: Optional[str] = None
    if not captured:
        sender = getattr(runner, "actions", None)
        if sender is None:
            raise _refusal("this stack cannot send action steps")
        message_id = sender.send_sqs(binding.queue_arn, body, key, case_id)
    output: dict[str, Any] = {
        "target": model.target,
        "kind": binding.kind,
        "messageId": message_id,
        "idempotencyKey": key,
        "enteredTime": entered,
        "captured": captured,
        "payloadSha256": hashlib.sha256(payload_text.encode()).hexdigest(),
        "payloadBytes": payload_bytes,
    }
    if payload_bytes <= MAX_RECORDED_PAYLOAD_BYTES:
        output["payload"] = storable(payload)
    runner.cases.append_event(
        case_id,
        "action_sent",
        actor=SYSTEM,
        step_id=step_id,
        title=str(step.get("title") or model.title or ""),
        output=output,
    )
    return {"status": "ok", "output": _result(output)}


def _result(data: Mapping[str, Any]) -> dict[str, Any]:
    """What an action step answers: never the payload."""
    return {
        "target": data.get("target"),
        "kind": data.get("kind"),
        "messageId": data.get("messageId"),
        "idempotencyKey": data.get("idempotencyKey"),
        "captured": bool(data.get("captured")),
    }
