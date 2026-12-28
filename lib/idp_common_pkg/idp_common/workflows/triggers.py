# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Triggers: what starts a case besides ``startCase`` (SPEC 8.3, decision D-22).

A definition's ``triggers`` list names two kinds (``models.S3Trigger``,
``models.SqsTrigger``):

* **s3**: an object created under ``prefix`` in the InputBucket starts a case. Every
  prefix lies under the intake root ``workflow-intake/``, so one static EventBridge rule
  on the InputBucket's Object Created events under that root feeds the trigger function,
  and the host's queue sender does not process an object under it as an ordinary
  document: the case's own ``run_profile`` step submits it, so it is processed once. The
  case starts at arrival, before any processing, so it exists even if processing fails.
  The case's ``inputs`` are built declaratively from the object (``build_inputs``): its
  ``s3://`` URI, its key, a segment of the key, a document attribute it carries, or
  the time it was uploaded. A
  trigger with ``body`` starts a case for a ``.json`` object only, and takes the
  object's members as inputs too (``body_inputs``), with the documents they name as the
  ``s3://`` URIs of files beside it.
* **sqs**: each message on a queue the definition binds starts a case whose ``inputs``
  are the message body. A message the trigger refuses is reported as a batch item
  failure, so it returns to the queue and, after the queue's ``maxReceiveCount``, moves
  to the queue's dead-letter queue; approval refuses a queue with no redrive policy.

Either way the case starts through ``Api.start_case``, the code path of the
``startCase`` operation (input schema validation, identifiers from the definition's
``identifiers``, the case store, the execution), as the system actor
``{"kind": "system", "id": "trigger:<workflowId>/<triggerId>"}``, with an idempotency
key derived from the arrival: the bucket, key and S3 ``sequencer`` of the object, or the
queue and SQS ``messageId`` of the message. A redelivery therefore returns the case the
first delivery started instead of starting a second one.

**Wiring.** Approving a revision with triggers records its claims in the definitions
table, in the same transaction that makes the revision live: ``TRIG#S3#<prefix>`` and
``TRIG#SQS#<queueArn>`` items naming the workflow, revision and trigger, which a claim of
another workflow refuses (two workflows never both start a case for one object or one
message), and the workflow's META ``triggers`` record of them. Before that transaction
it creates an event source mapping from each newly claimed queue to the trigger function,
and deletes those again if the transaction fails, so the previous revision stays live
and wired; after it, it deletes the mappings of queues the new revision dropped.
Retiring the live revision deletes its claims, then its mappings. Runtime matching reads
the claims only: the trigger function looks up each folder of an object's key
(``ancestor_prefixes``) and the longest claimed one wins.

Nothing here logs an object key, an attribute value, a message body or an input.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .models import (
    TRIGGER_BODY_MAX_BYTES,
    TRIGGER_INTAKE_ROOT,
    TRIGGER_MAX_DEPTH,
    AttributeSource,
    KeySegmentSource,
    KeySource,
    ObjectUriSource,
    S3Trigger,
    SqsBinding,
    SqsTrigger,
    UploadTimeSource,
    WorkflowDefinition,
)

logger = logging.getLogger(__name__)

#: Re-exported: the InputBucket prefix every s3 trigger prefix lies under.
INTAKE_ROOT = TRIGGER_INTAKE_ROOT
#: The tag a customer queue carries before the trigger function may read it; the
#: function's role, and the Workflow API's queue check at approval, are conditioned on it.
SOURCE_TAG = "idp:workflow-source"
#: Messages per invocation of the trigger function from one queue.
SQS_BATCH_SIZE = 10
#: How many folders of a key the trigger function looks a claim up for, nearest the
#: root first; no trigger prefix is deeper (``models.TRIGGER_MAX_DEPTH``).
MAX_PREFIX_DEPTH = TRIGGER_MAX_DEPTH
#: The probe object GuardDuty Malware Protection writes into a protected bucket (and
#: under each prefix of a prefix-scoped plan); the queue sender skips the same key.
MALWARE_VALIDATION_OBJECT_KEY = "malware-protection-resource-validation-object"

S3_CLAIM_PREFIX = "TRIG#S3#"
SQS_CLAIM_PREFIX = "TRIG#SQS#"
CLAIM_SK = "TRIGGER"


class TriggerWiringError(RuntimeError):
    """A queue or an event source mapping cannot be wired as the revision needs."""


def s3_claim_key(prefix: str) -> dict[str, str]:
    return {"PK": f"{S3_CLAIM_PREFIX}{prefix}", "SK": CLAIM_SK}


def sqs_claim_key(queue_arn: str) -> dict[str, str]:
    return {"PK": f"{SQS_CLAIM_PREFIX}{queue_arn}", "SK": CLAIM_SK}


def trigger_actor(workflow_id: str, trigger_id: str) -> dict[str, str]:
    """The system actor a trigger starts its cases as."""
    return {"kind": "system", "id": f"trigger:{workflow_id}/{trigger_id}"}


def _digest(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def s3_idempotency_key(
    workflow_id: str, trigger_id: str, bucket: str, key: str, version: str
) -> str:
    """One object upload's key: an EventBridge redelivery of the same Object Created
    event carries the same ``sequencer``; a new upload of the same key does not."""
    return f"trigger:{workflow_id}/{trigger_id}:{_digest(bucket, key, version)}"


def sqs_idempotency_key(
    workflow_id: str, trigger_id: str, queue_arn: str, message_id: str
) -> str:
    """One message's key: SQS redelivers a message with the same ``messageId``."""
    return f"trigger:{workflow_id}/{trigger_id}:{_digest(queue_arn, message_id)}"


def ancestor_prefixes(key: str) -> list[str]:
    """Every folder of ``key`` below the intake root, longest first: the prefixes an
    s3 trigger claiming the key could have."""
    if not key.startswith(INTAKE_ROOT):
        return []
    segments = key.split("/")[:-1]
    out = []
    for depth in range(len(segments), 1, -1):
        prefix = "/".join(segments[:depth]) + "/"
        out.append(prefix)
    return out[-MAX_PREFIX_DEPTH:]


def is_document_key(key: str) -> bool:
    """Whether an object under the root is a document a trigger may start a case for:
    not a folder marker, an attributes sidecar or GuardDuty's probe object."""
    from ..document_attributes import is_sidecar_key

    name = key.rsplit("/", 1)[-1]
    return (
        bool(name)
        and not is_sidecar_key(key)
        and (name != MALWARE_VALIDATION_OBJECT_KEY)
    )


def _plain(value: Any) -> Any:
    """An attribute value as the case store takes it: floats as Decimal."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _upload_time(value: dt.datetime, form: str) -> str:
    """``value`` in UTC as a date-time to the second, or as its date."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    utc = value.astimezone(dt.timezone.utc)
    if form == "date":
        return utc.date().isoformat()
    return utc.isoformat(timespec="seconds").replace("+00:00", "Z")


def build_inputs(
    trigger: S3Trigger,
    bucket: str,
    key: str,
    attributes: Mapping[str, Any],
    uploaded_at: Optional[dt.datetime] = None,
) -> dict[str, Any]:
    """The case's ``inputs`` for an object, from the trigger's declared sources.
    ``uploaded_at`` is the object's ``LastModified``. A source the object does not have
    (a missing attribute, a segment past the key's end, no upload time) leaves its
    input unset, for the input schema to judge."""
    segments = key.split("/")
    inputs: dict[str, Any] = {}
    for name, source in trigger.inputs.items():
        if isinstance(source, ObjectUriSource):
            inputs[name] = f"s3://{bucket}/{key}"
        elif isinstance(source, KeySource):
            inputs[name] = key
        elif isinstance(source, KeySegmentSource):
            if -len(segments) <= source.index < len(segments):
                segment = segments[source.index]
                if segment:
                    inputs[name] = segment
        elif isinstance(source, AttributeSource):
            if source.name in attributes and attributes[source.name] not in (None, ""):
                inputs[name] = _plain(attributes[source.name])
        elif isinstance(source, UploadTimeSource):
            if uploaded_at is not None:
                inputs[name] = _upload_time(uploaded_at, source.format)
    return inputs


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a number the case store can hold")


def _json_object(raw: bytes) -> Optional[dict[str, Any]]:
    """``raw`` as a JSON object, its numbers read exactly as a message body's are, or
    None when it is not one. ``NaN`` and ``Infinity`` are refused, and so is nesting
    deeper than the parser goes."""
    try:
        value = json.loads(raw, parse_float=Decimal, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def body_inputs(
    trigger: S3Trigger, bucket: str, key: str, raw: bytes
) -> tuple[Optional[dict[str, Any]], str]:
    """The case's inputs from the body of the JSON object at ``key``, before the
    trigger's ``inputs`` replace members of the same name: the body's members, with a
    document input's file name, or list of them, as the ``s3://`` URI of the file
    beside the object. A name is one key segment, so a body cannot name a document in
    another folder. A document input that is absent or null is left for the input
    schema to judge. Returns ``(None, why)`` when the body cannot start a case; ``why``
    quotes nothing from it."""
    from ..s3_targets import assert_object_name

    if len(raw) > TRIGGER_BODY_MAX_BYTES:
        return None, f"its body is over {TRIGGER_BODY_MAX_BYTES} bytes"
    body = _json_object(raw)
    if body is None:
        return None, "its body is not a JSON object"
    folder = key.rsplit("/", 1)[0]
    for name in trigger.body.documents if trigger.body else []:
        value = body.get(name)
        if value is None:
            continue
        names = value if isinstance(value, list) else [value]
        try:
            for file_name in names:
                assert_object_name(file_name, what=name)
        except ValueError:
            why = f"its document input {name!r} is not a file name or a list of them"
            return None, why
        uris = [f"s3://{bucket}/{folder}/{file_name}" for file_name in names]
        body[name] = uris if isinstance(value, list) else uris[0]
    return body, ""


# ---------------------------------------------------------------------------
# Claims: which live revision owns a prefix or a queue
# ---------------------------------------------------------------------------


class TriggerStore:
    """The trigger claims in the definitions table."""

    def __init__(self, table: Any) -> None:
        self.table = table

    def match(self, key: str) -> Optional[dict[str, Any]]:
        """The claim of the longest prefix of ``key`` an s3 trigger claims, or None."""
        prefixes = ancestor_prefixes(key)
        if not prefixes:
            return None
        found: dict[str, dict[str, Any]] = {}
        # The table resource's client takes and returns plain values, as
        # DefinitionStore's transactions use it.
        client = self.table.meta.client
        request: dict[str, Any] = {
            self.table.name: {
                "Keys": [s3_claim_key(p) for p in prefixes],
                "ConsistentRead": True,
            }
        }
        for _ in range(5):
            response = client.batch_get_item(RequestItems=request)
            for item in response.get("Responses", {}).get(self.table.name, []):
                found[str(item["PK"])[len(S3_CLAIM_PREFIX) :]] = dict(item)
            request = response.get("UnprocessedKeys") or {}
            if not request:
                break
        if request:  # pragma: no cover - DynamoDB throttling every retry
            raise RuntimeError("the trigger claims could not be read")
        for prefix in prefixes:
            if prefix in found:
                return {**found[prefix], "prefix": prefix}
        return None

    def for_queue(self, queue_arn: str) -> Optional[dict[str, Any]]:
        return self.table.get_item(
            Key=sqs_claim_key(queue_arn), ConsistentRead=True
        ).get("Item")

    def claimed_by_others(
        self, workflow_id: str, prefixes: list[str], queues: list[str]
    ) -> list[str]:
        """Why another workflow's claims stand in the way of these, one line each."""
        problems = []
        for prefix in prefixes:
            item = self.table.get_item(Key=s3_claim_key(prefix)).get("Item")
            if item and item.get("workflowId") != workflow_id:
                problems.append(
                    f"prefix {prefix!r} is claimed by workflow "
                    f"{item.get('workflowId')!r} (revision {item.get('revision')}); "
                    "two workflows cannot both start a case for one object"
                )
        for queue in queues:
            item = self.for_queue(queue)
            if item and item.get("workflowId") != workflow_id:
                problems.append(
                    f"queue {queue} is read by workflow {item.get('workflowId')!r} "
                    f"(revision {item.get('revision')}); a queue starts cases of one "
                    "workflow"
                )
        return problems


# ---------------------------------------------------------------------------
# Approval and retirement: what changes, and the AWS side of it
# ---------------------------------------------------------------------------


@dataclass
class TriggerWiring:
    """Event source mappings from customer queues to the trigger function, and the
    checks a queue passes before one is created. The Workflow API function's role may
    create, update and delete event source mappings of the trigger function only, and
    read only queues tagged ``idp:workflow-source = true``."""

    #: A boto3 ``lambda`` client.
    lambda_client: Any
    #: A boto3 ``sqs`` client.
    sqs_client: Any
    #: The trigger function's ARN.
    function_arn: str
    #: The trigger function's timeout, in seconds: Lambda refuses a mapping from a
    #: queue whose visibility timeout is shorter.
    function_timeout: int = 60

    def queue_problems(self, queue_arn: str) -> list[str]:
        """Why a queue cannot start cases: unreadable (missing, or not tagged), no
        redrive policy, or a visibility timeout shorter than the function's."""
        from botocore.exceptions import ClientError

        parts = queue_arn.split(":")
        try:
            url = self.sqs_client.get_queue_url(
                QueueName=parts[5], QueueOwnerAWSAccountId=parts[4]
            )["QueueUrl"]
            attributes = self.sqs_client.get_queue_attributes(
                QueueUrl=url, AttributeNames=["RedrivePolicy", "VisibilityTimeout"]
            ).get("Attributes", {})
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "")
            logger.warning("Rejecting a trigger queue the stack cannot read: %s", code)
            return [
                f"queue {queue_arn} cannot be read ({code}): it must exist in this "
                f"stack's account and Region and carry the tag {SOURCE_TAG} = true"
            ]
        problems = []
        if not attributes.get("RedrivePolicy"):
            problems.append(
                f"queue {queue_arn} has no redrive policy: a message the trigger "
                "refuses returns to the queue, so it needs a dead-letter queue to end "
                "in rather than being received until it expires"
            )
        visibility = int(attributes.get("VisibilityTimeout") or 0)
        if visibility < self.function_timeout:
            problems.append(
                f"queue {queue_arn} has a visibility timeout of {visibility} seconds; "
                f"the trigger function needs at least {self.function_timeout}"
            )
        return problems

    def create_mapping(self, queue_arn: str) -> str:
        """Create the mapping and return its UUID."""
        from botocore.exceptions import ClientError

        try:
            created = self.lambda_client.create_event_source_mapping(
                EventSourceArn=queue_arn,
                FunctionName=self.function_arn,
                BatchSize=SQS_BATCH_SIZE,
                FunctionResponseTypes=["ReportBatchItemFailures"],
                Enabled=True,
            )
        except ClientError as error:
            detail = error.response.get("Error", {})
            if detail.get("Code") == "ResourceConflictException":
                raise TriggerWiringError(
                    f"queue {queue_arn} already has an event source mapping to the "
                    "trigger function, left by an earlier wiring; delete it, then "
                    "approve again"
                ) from error
            raise TriggerWiringError(
                f"Lambda refused the event source mapping from queue {queue_arn}: "
                f"{detail.get('Code', 'Error')}: {str(detail.get('Message', ''))[:300]}"
            ) from error
        return str(created["UUID"])

    def delete_mapping(self, uuid: str) -> None:
        from botocore.exceptions import ClientError

        try:
            self.lambda_client.delete_event_source_mapping(UUID=uuid)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == (
                "ResourceNotFoundException"
            ):
                return
            raise TriggerWiringError(
                f"event source mapping {uuid} could not be deleted: "
                f"{error.response.get('Error', {}).get('Code', 'Error')}"
            ) from error


@dataclass
class TriggerPlan:
    """What approving (or retiring) a revision changes in the trigger wiring."""

    workflow_id: str
    revision: int
    #: The revision's s3 claims: prefix to trigger id.
    s3: dict[str, str] = field(default_factory=dict)
    #: The revision's sqs claims: queue ARN to trigger id.
    sqs: dict[str, str] = field(default_factory=dict)
    #: The live revision's record (META ``triggers``), as read.
    previous: dict[str, Any] = field(default_factory=dict)
    #: Mapping UUIDs by queue: kept from the previous revision, or created for this one.
    mappings: dict[str, str] = field(default_factory=dict)
    #: Mappings created for this approval, by queue (deleted if it fails).
    created: dict[str, str] = field(default_factory=dict)

    @property
    def previous_s3(self) -> dict[str, str]:
        return dict(self.previous.get("s3") or {})

    @property
    def previous_sqs(self) -> dict[str, dict[str, str]]:
        return {k: dict(v) for k, v in (self.previous.get("sqs") or {}).items()}

    @property
    def new_queues(self) -> list[str]:
        return sorted(set(self.sqs) - set(self.previous_sqs))

    @property
    def dropped_mappings(self) -> dict[str, str]:
        """Queue to mapping UUID, for the queues the previous revision read and this
        one does not."""
        return {
            queue: str(record.get("mappingUuid") or "")
            for queue, record in sorted(self.previous_sqs.items())
            if queue not in self.sqs
        }

    @property
    def changes_anything(self) -> bool:
        return bool(self.s3 or self.sqs or self.previous_s3 or self.previous_sqs)

    def record(self) -> dict[str, Any]:
        """META ``triggers`` for the revision: what retirement and the next approval
        read to unwire it."""
        return {
            "revision": self.revision,
            "s3": dict(self.s3),
            "sqs": {
                queue: {"triggerId": trigger_id, "mappingUuid": self.mappings[queue]}
                for queue, trigger_id in sorted(self.sqs.items())
            },
        }

    def entries(self) -> list[dict[str, Any]]:
        """The transaction items that move the claims to this revision. A claim is put
        only where no other workflow holds it, and removed only where this workflow
        does."""
        own = {
            "ConditionExpression": "attribute_not_exists(PK) OR workflowId = :wf",
            "ExpressionAttributeValues": {":wf": self.workflow_id},
        }
        out: list[dict[str, Any]] = []
        for prefix, trigger_id in sorted(self.s3.items()):
            out.append(
                {
                    "Put": {
                        "Item": {
                            **s3_claim_key(prefix),
                            "kind": "s3",
                            "workflowId": self.workflow_id,
                            "revision": self.revision,
                            "triggerId": trigger_id,
                        },
                        **own,
                    }
                }
            )
        for queue, trigger_id in sorted(self.sqs.items()):
            out.append(
                {
                    "Put": {
                        "Item": {
                            **sqs_claim_key(queue),
                            "kind": "sqs",
                            "workflowId": self.workflow_id,
                            "revision": self.revision,
                            "triggerId": trigger_id,
                            "mappingUuid": self.mappings[queue],
                        },
                        **own,
                    }
                }
            )
        for prefix in sorted(set(self.previous_s3) - set(self.s3)):
            out.append({"Delete": {"Key": s3_claim_key(prefix), **own}})
        for queue in sorted(set(self.previous_sqs) - set(self.sqs)):
            out.append({"Delete": {"Key": sqs_claim_key(queue), **own}})
        return out


def plan_for(
    workflow_id: str,
    revision: int,
    definition: Optional[WorkflowDefinition],
    previous: Optional[Mapping[str, Any]],
) -> TriggerPlan:
    """The plan for making ``revision`` live (``definition``), or for leaving the
    workflow with no live revision (``definition`` None), over the live revision's
    record ``previous``."""
    plan = TriggerPlan(
        workflow_id=workflow_id, revision=revision, previous=dict(previous or {})
    )
    for trigger in definition.triggers if definition is not None else []:
        if isinstance(trigger, S3Trigger):
            plan.s3[trigger.prefix] = trigger.id
        elif isinstance(trigger, SqsTrigger):
            binding = definition.bindings[trigger.queue]  # type: ignore[union-attr]
            assert isinstance(binding, SqsBinding)
            plan.sqs[binding.queue_arn] = trigger.id
    for queue, record in plan.previous_sqs.items():
        if queue in plan.sqs:
            plan.mappings[queue] = str(record.get("mappingUuid") or "")
    return plan


def wire(plan: TriggerPlan, wiring: Optional[TriggerWiring]) -> None:
    """Check every newly claimed queue, then create its mapping. Raises
    ``TriggerWiringError`` with every problem found, after deleting any mapping it
    created, so nothing is left wired for a revision that is not approved."""
    if not plan.new_queues:
        return
    if wiring is None:
        raise TriggerWiringError(
            "an sqs trigger needs the trigger function, which this stack does not have"
        )
    problems = [p for queue in plan.new_queues for p in wiring.queue_problems(queue)]
    if problems:
        raise TriggerWiringError("; ".join(problems[:5]))
    try:
        for queue in plan.new_queues:
            plan.created[queue] = wiring.create_mapping(queue)
            plan.mappings[queue] = plan.created[queue]
    except TriggerWiringError:
        unwire_created(plan, wiring)
        raise


def unwire_created(plan: TriggerPlan, wiring: Optional[TriggerWiring]) -> list[str]:
    """Delete the mappings this plan created (its approval failed). Returns the UUIDs
    that could not be deleted, which are logged at ERROR."""
    left = _delete_all(wiring, dict(plan.created))
    plan.created.clear()
    return left


def unwire_dropped(plan: TriggerPlan, wiring: Optional[TriggerWiring]) -> list[str]:
    """Delete the mappings of queues the previous revision read and the new state does
    not, once the claims have moved. Returns the UUIDs left behind. A mapping left
    behind starts nothing: the trigger function refuses a message from a queue no live
    revision claims, so it returns to the queue and ends in its dead-letter queue."""
    return _delete_all(wiring, plan.dropped_mappings)


def _delete_all(wiring: Optional[TriggerWiring], mappings: Mapping[str, str]) -> list:
    left = []
    for queue, uuid in mappings.items():
        if not uuid:
            continue
        try:
            if wiring is None:
                raise TriggerWiringError("this stack has no trigger wiring")
            wiring.delete_mapping(uuid)
        except TriggerWiringError:
            logger.error(
                "event source mapping %s (a workflow trigger's) was left behind; "
                "delete it by hand",
                uuid,
                exc_info=True,
            )
            left.append(uuid)
    return left


# ---------------------------------------------------------------------------
# The trigger function: arrivals start cases
# ---------------------------------------------------------------------------


@dataclass
class TriggerRunner:
    """Starts the cases arrivals call for, through ``Api.start_case``."""

    #: An ``api.Api`` with its case store, definition store and state machines.
    api: Any
    store: TriggerStore
    #: A boto3 ``s3`` client, to read an arriving object's metadata, sidecar and, for a
    #: trigger with ``body``, its body.
    s3: Any
    #: The InputBucket: an s3 trigger reads objects of this bucket only.
    input_bucket: str
    #: Reads a revision's definition (``DefinitionStore.get_revision``); defaults to
    #: the API's store.
    get_revision: Optional[Callable[..., Mapping[str, Any]]] = None

    def _revision(self, workflow_id: str, revision: int) -> Mapping[str, Any]:
        reader = self.get_revision or self.api.definitions.get_revision
        return reader("workflow", workflow_id, revision)

    def _start(
        self,
        claim: Mapping[str, Any],
        inputs: Mapping[str, Any],
        idempotency_key: str,
    ) -> str:
        """``started``, ``duplicate`` or ``refused``. A refusal is logged at WARNING
        with the error's type and counted as ``TriggerRefused``; its message is not
        logged, because a schema error quotes the input."""
        workflow_id = str(claim["workflowId"])
        trigger_id = str(claim["triggerId"])
        started = self.api.start_case_for_trigger(
            trigger_actor(workflow_id, trigger_id),
            {
                "workflowId": workflow_id,
                "revision": int(claim["revision"]),
                "inputs": dict(inputs),
                "idempotencyKey": idempotency_key,
            },
        )
        if "refused" in started:
            logger.warning(
                "Rejecting an arrival for workflow %s trigger %s: %s",
                workflow_id,
                trigger_id,
                started["refused"],
            )
            self.api.metrics.emit("TriggerRefused", 1, WorkflowId=workflow_id)
            return "refused"
        return "started" if started.get("created") else "duplicate"

    # --- s3 ---------------------------------------------------------------------

    def on_object(self, detail: Mapping[str, Any]) -> str:
        """Handle one InputBucket Object Created event's ``detail``. Returns the
        outcome; raises only for a fault worth Lambda's retry (a throttled read)."""
        from botocore.exceptions import ClientError

        from ..document_attributes import read_object_attributes

        bucket = str((detail.get("bucket") or {}).get("name") or "")
        obj = detail.get("object") or {}
        key = str(obj.get("key") or "")
        if bucket != self.input_bucket:
            return "other-bucket"
        if not key.startswith(INTAKE_ROOT):
            return "outside-root"
        if not is_document_key(key):
            return "not-a-document"
        claim = self.store.match(key)
        if claim is None:
            logger.warning("No live workflow trigger claims an object under the root")
            self.api.metrics.emit("TriggerUnmatched", 1)
            return "unmatched"
        rev = self._revision(str(claim["workflowId"]), int(claim["revision"]))
        definition = WorkflowDefinition.model_validate(rev["definition"])
        trigger = next(
            (
                t
                for t in definition.triggers
                if isinstance(t, S3Trigger)
                and t.id == claim["triggerId"]
                and t.prefix == claim["prefix"]
            ),
            None,
        )
        if trigger is None:  # a claim and its revision disagree: never start
            logger.error(
                "Workflow %s revision %s has no s3 trigger %s on its claimed prefix",
                claim["workflowId"],
                claim["revision"],
                claim["triggerId"],
            )
            self.api.metrics.emit("TriggerUnmatched", 1)
            return "unmatched"
        if trigger.body is not None and not key.lower().endswith(".json"):
            # A document a JSON file names: the JSON file starts the case.
            return "not-json"
        try:
            head = self.s3.head_object(Bucket=bucket, Key=key)
            raw = self._read_body(bucket, key) if trigger.body is not None else None
        except ClientError as error:
            if str(error.response.get("Error", {}).get("Code")) in (
                "404",
                "NoSuchKey",
                "NotFound",
            ):
                logger.warning("An arriving object was gone before its case started")
                return "gone"
            raise
        attributes = (
            read_object_attributes(
                head.get("Metadata") or {}, bucket, self.s3, document_key=key
            ).attributes
            if any(isinstance(s, AttributeSource) for s in trigger.inputs.values())
            else {}
        )
        version = str(
            obj.get("sequencer")
            or obj.get("version-id")
            or obj.get("etag")
            or head.get("ETag")
            or ""
        )
        inputs = build_inputs(
            trigger, bucket, key, attributes, head.get("LastModified")
        )
        if raw is not None:
            body, why = body_inputs(trigger, bucket, key, raw)
            if body is None:
                logger.warning(
                    "Rejecting an arrival for workflow %s trigger %s: %s",
                    claim["workflowId"],
                    trigger.id,
                    why,
                )
                self.api.metrics.emit(
                    "TriggerRefused", 1, WorkflowId=str(claim["workflowId"])
                )
                return "refused"
            inputs = {**body, **inputs}
        return self._start(
            claim,
            inputs,
            s3_idempotency_key(
                str(claim["workflowId"]), trigger.id, bucket, key, version
            ),
        )

    def _read_body(self, bucket: str, key: str) -> bytes:
        """The object's body, read to one byte past ``TRIGGER_BODY_MAX_BYTES`` at most:
        enough for ``body_inputs`` to tell that it is too large."""
        stream = self.s3.get_object(Bucket=bucket, Key=key)["Body"]
        try:
            return stream.read(TRIGGER_BODY_MAX_BYTES + 1)
        finally:
            stream.close()

    # --- sqs --------------------------------------------------------------------

    def on_messages(self, records: list[Mapping[str, Any]]) -> dict[str, Any]:
        """Handle an SQS event source batch. Returns the partial-batch response: every
        message that did not start (or find) its case is a failure, so it returns to
        the queue, and after ``maxReceiveCount`` receives moves to its dead-letter
        queue."""
        failures: list[dict[str, str]] = []
        claims: dict[str, Optional[dict[str, Any]]] = {}
        for record in records:
            message_id = str(record.get("messageId") or "")
            try:
                outcome = self._on_message(record, claims)
            except Exception:  # noqa: BLE001 - one message's fault never fails the batch
                logger.error("A workflow trigger message failed", exc_info=True)
                outcome = "failed"
            if outcome not in ("started", "duplicate"):
                failures.append({"itemIdentifier": message_id})
        return {"batchItemFailures": failures}

    def _on_message(
        self,
        record: Mapping[str, Any],
        claims: dict[str, Optional[dict[str, Any]]],
    ) -> str:
        queue = str(record.get("eventSourceARN") or "")
        message_id = str(record.get("messageId") or "")
        if queue not in claims:
            claims[queue] = self.store.for_queue(queue)
        claim = claims[queue]
        if claim is None:
            logger.warning("Rejecting a message from a queue no live trigger reads")
            self.api.metrics.emit("TriggerUnmatched", 1)
            return "unclaimed"
        try:
            body = json.loads(str(record.get("body") or ""), parse_float=Decimal)
        except ValueError:
            body = None
        if not isinstance(body, dict) or not message_id:
            logger.warning(
                "Rejecting a message for workflow %s: its body is not a JSON object",
                claim["workflowId"],
            )
            self.api.metrics.emit(
                "TriggerRefused", 1, WorkflowId=str(claim["workflowId"])
            )
            return "refused"
        return self._start(
            claim,
            body,
            sqs_idempotency_key(
                str(claim["workflowId"]), str(claim["triggerId"]), queue, message_id
            ),
        )


__all__ = [
    "INTAKE_ROOT",
    "SOURCE_TAG",
    "TriggerPlan",
    "TriggerRunner",
    "TriggerStore",
    "TriggerWiring",
    "TriggerWiringError",
    "ancestor_prefixes",
    "body_inputs",
    "build_inputs",
    "plan_for",
    "s3_idempotency_key",
    "sqs_idempotency_key",
    "trigger_actor",
    "unwire_created",
    "unwire_dropped",
    "wire",
]
