# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The case store: an append-only event log per case, and the replay that folds it.

One DynamoDB table (``CasesTable``) holds, per case:

* ``CASE#<id>`` / ``META``: the case summary, and the counter events are numbered from;
* ``CASE#<id>`` / ``EV#<seq:08d>``: one event, written once with a conditional put;
* ``IDENT#<key>#<value>`` / ``CASE#<id>``: one per identifier, for correlation and search;
* ``IDEMP#<key>`` / ``IDEMP``: an idempotency key, mapping to the case it started.

A calibration case (``calibration`` on META, ``{runId, name}``) is a test case a
calibration run started. Every item of it carries ``expiresAt``, the table's time to live
(seven days after the run started), and it writes no ``IDENT#`` items, so no search or
correlation ever finds it (``calibration``).

``META`` also carries ``wfIndexPk`` / ``wfIndexSk`` (``WF#<workflowId>`` and
``<startedAt>#<caseId>``), the keys of the ``WorkflowCases`` index ``listCases`` reads
for one workflow, and ``allIndexPk`` (the constant ``CASES``), which with ``wfIndexSk``
keys the ``AllCases`` index it reads for every workflow. ``AllCases`` is one partition:
that suits the volumes of this preview and is a known limit on its write rate.

The case context a decision reads (``inputs``, ``policy``, ``facts``, ``decisions``,
``answers``, ``accumulators``, ``documents``, plus whatever steps export) is never stored.
It is folded from the events by ``fold``. Replay is therefore exact: the state at any
event is the fold of the events up to it, and it needs no Step Functions history.

Identifier values are data: they are stored, and shown to callers who may read the case,
including in the plain-language summary of ``case_started`` ("Claim CLM-1 received for
policy HPM-1"), but never logged. The case's title (``case_title``) holds them too, and
its review items show it to the people who work their queues. Nothing in this module
logs a value it was given, a summary or a title.
"""

from __future__ import annotations

import copy
import datetime as dt
import uuid
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any, Optional

META = "META"
EVENT_PREFIX = "EV#"
WF_INDEX = "WorkflowCases"
ALL_INDEX = "AllCases"
ALL_INDEX_PK = "CASES"

#: Event types the runtime writes. ``fold`` refuses an event of another type, so a new
#: type cannot be written without being given a meaning in replay.
EVENT_TYPES = frozenset(
    {
        "case_started",
        "step_started",
        "document_submitted",
        "document_result",
        "decision_evaluated",
        "context_exported",
        "lookup_result",
        "task_created",
        "task_answered",
        "task_expired",
        "wait_started",
        "wait_resolved",
        "action_sent",
        "agent_output",
        "accumulator_applied",
        "verdict",
        "verdict_confirmed",
        "verdict_reversed",
        "error",
    }
)

CASE_STATUSES = ("running", "waiting", "closed", "failed")
MAX_IDENTIFIERS = 10
MAX_IDENTIFIER_CHARS = 256


class CaseError(ValueError):
    """A request the case store cannot carry out as given."""


class CaseNotFound(LookupError):
    """No case with that id."""


class ConcurrentEvent(RuntimeError):
    """An event slot was taken by a concurrent writer; the caller retries."""


def now_iso() -> str:
    return (
        dt.datetime.now(dt.timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def new_case_id() -> str:
    """A sortable, unguessable case id: ``c-`` + 12 hex time + 20 hex random.

    Its shape is ``ids.CASE_ID_PATTERN``, which is how a case item's key is told from a
    document's (``review_queues.keys.is_case_key``).
    """
    millis = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    return f"c-{millis:012x}{uuid.uuid4().hex[:20]}"


def event_sk(seq: int) -> str:
    return f"{EVENT_PREFIX}{seq:08d}"


def ident_pk(key: str, value: str) -> str:
    return f"IDENT#{key}#{value}"


def normalize_identifiers(identifiers: Optional[Mapping[str, Any]]) -> dict[str, str]:
    """Identifier keys and values as stored: keys lowercase words, values trimmed text."""
    out: dict[str, str] = {}
    for key, value in (identifiers or {}).items():
        if (
            not isinstance(key, str)
            or not key.replace("_", "").isalnum()
            or not key[:1].isalpha()
        ):
            raise CaseError(
                f"identifier name {key!r} must be a word (letters, digits, _)"
            )
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise CaseError(f"identifier {key!r} must be text or an integer")
        text = str(value).strip()
        if not text or len(text) > MAX_IDENTIFIER_CHARS or "#" in text:
            raise CaseError(
                f"identifier {key!r} must be 1 to {MAX_IDENTIFIER_CHARS} characters with no '#'"
            )
        out[key.lower()] = text
    if len(out) > MAX_IDENTIFIERS:
        raise CaseError(f"at most {MAX_IDENTIFIERS} identifiers")
    return out


def case_title(case: Mapping[str, Any]) -> str:
    """What people call a case: its identifiers in words, by name, such as "Order
    number 1042 · Region west". A case with none is "Case" and the end of its id,
    which tells cases apart; the start of the id is when the case began."""
    words = [
        f"{key[:1].upper()}{key[1:].replace('_', ' ')} {value}"
        for key, value in sorted((case.get("identifiers") or {}).items())
    ]
    return " · ".join(words) or f"Case {case['caseId'][-8:]}"


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def empty_context() -> dict[str, Any]:
    return {
        "caseId": "",
        "workflow": {},
        "ruleSet": {},
        "inputs": {},
        "identifiers": {},
        "policy": None,
        "facts": {},
        "decisions": {},
        "answers": {},
        "accumulators": {},
        "documents": [],
        "verdict": None,
    }


def fold(
    events: Iterable[Mapping[str, Any]], *, at_seq: Optional[int] = None
) -> dict[str, Any]:
    """The case context after the events up to ``at_seq`` (all of them when None).

    Pure: the same events always give the same context. Events must be in sequence
    order, starting with ``case_started``.
    """
    context = empty_context()
    last = 0
    for event in events:
        seq = int(event["seq"])
        if at_seq is not None and seq > at_seq:
            break
        if seq <= last:
            raise CaseError(f"events out of order: {seq} after {last}")
        last = seq
        kind = event.get("type")
        if kind not in EVENT_TYPES:
            raise CaseError(f"event {seq} has unknown type {kind!r}")
        data = event.get("output") or {}
        step = event.get("stepId") or ""
        if kind == "case_started":
            context["caseId"] = data.get("caseId", "")
            context["workflow"] = dict(data.get("workflow") or {})
            context["ruleSet"] = dict(data.get("ruleSet") or {})
            context["inputs"] = copy.deepcopy(data.get("inputs") or {})
            context["identifiers"] = dict(data.get("identifiers") or {})
        elif kind == "document_submitted":
            context["documents"].append(
                {
                    "stepId": step,
                    "key": data.get("key", ""),
                    "class": data.get("class", ""),
                    "label": data.get("label", ""),
                    "status": "submitted",
                }
            )
        elif kind == "document_result":
            for document in context["documents"]:
                if document["key"] == data.get("key"):
                    document["status"] = data.get("status", document["status"])
                    document["class"] = data.get("class") or document["class"]
            # A wait_document step's document was not submitted by the case, so its
            # entry is added by its result, as the state machine's Assign adds it.
            if not any(
                d["stepId"] == step and d["key"] == data.get("key")
                for d in context["documents"]
            ):
                context["documents"].append(
                    {
                        "stepId": step,
                        "key": data.get("key", ""),
                        "class": data.get("class", ""),
                        "label": data.get("label", ""),
                        "status": data.get("status", ""),
                    }
                )
            context["facts"][step] = copy.deepcopy(data.get("facts") or {})
        elif kind == "decision_evaluated":
            # One item of a decision with forEach carries its position as ``item``;
            # the step's own event, after its items, holds their list (maybe empty).
            if "item" not in data:
                context["decisions"][step] = copy.deepcopy(data.get("outputs", {}))
        elif kind == "context_exported":
            for key, value in (data.get("values") or {}).items():
                if key in ("caseId", "workflow", "ruleSet"):
                    raise CaseError(f"event {seq} exports reserved context key {key!r}")
                context[key] = copy.deepcopy(value)
        elif kind == "lookup_result":
            # A lookup that binds the case's rule set (a policy, or a record that
            # names one) records it; the state machine makes the same assignment, so
            # replay and the execution agree.
            if "ruleSet" in data:
                context["ruleSet"] = copy.deepcopy(data["ruleSet"])
        elif kind == "task_answered":
            context["answers"][step] = copy.deepcopy(data.get("answers") or {})
        elif kind == "accumulator_applied":
            context["accumulators"].update(copy.deepcopy(data.get("after") or {}))
        elif kind == "agent_output":
            # Provenance only: the output itself reaches the context through the
            # step's export, which is recorded as context_exported.
            context.setdefault("agentOutputs", []).append(step)
        elif kind == "verdict":
            context["verdict"] = copy.deepcopy(data)
        elif kind == "verdict_reversed" and context["verdict"] is not None:
            context["verdict"] = dict(context["verdict"], status="reversed")
        elif kind == "verdict_confirmed" and context["verdict"] is not None:
            context["verdict"] = dict(context["verdict"], status="confirmed")
        # step_started, wait_*, task_created, task_expired, action_sent and error
        # change no context.
    return context


def summarize(event: Mapping[str, Any]) -> str:
    """One plain-language line for the case timeline.

    The ``case_started`` line names the claim and policy numbers when the case has them:
    a summary is shown only to callers who may read the case, as its identifiers are.
    Never log one.
    """
    kind = event.get("type", "")
    data = event.get("output") or {}
    step = event.get("stepId") or ""
    title = event.get("title") or step
    if kind == "case_started":
        identifiers = data.get("identifiers") or {}
        claim = identifiers.get("claim_number")
        policy = identifiers.get("policy_number")
        if claim and policy:
            return f"Claim {claim} received for policy {policy}"
        if claim:
            return f"Claim {claim} received"
        if policy:
            return f"Case for policy {policy} started"
        workflow = data.get("workflow") or {}
        return (
            f"{workflow.get('name') or workflow.get('id') or 'Workflow'} case started"
        )
    if kind == "step_started":
        return f"Started {title}"
    if kind == "document_submitted":
        return f"Sent a document for processing ({title})"
    if kind == "document_result":
        return f"Document processing finished: {data.get('status', 'unknown').lower()}"
    if kind == "decision_evaluated":
        outcome = data.get("outcome", "ok")
        names = ", ".join(data.get("decisionNames") or []) or "decisions"
        outputs = data.get("outputs")
        if outcome == "ok":
            line = f"Evaluated {names}"
            if isinstance(outputs, list):
                line += f" for {len(outputs)} item{'' if len(outputs) == 1 else 's'}"
        elif outcome == "info_not_found":
            missing = ", ".join(
                sorted({m.get("item", "") for m in data.get("missing") or []})
            )
            line = f"Could not decide: missing {missing}"
        else:
            line = f"Referred: {data.get('reason', 'the decision could not be made')}"
        item = data.get("item")
        return f"Item {item + 1}: {line}" if isinstance(item, int) else line
    if kind == "context_exported":
        return f"Recorded {', '.join(sorted((data.get('values') or {}).keys()))}"
    if kind == "lookup_result":
        service = data.get("service", "")
        if not data.get("found", True):
            return f"Looked up the {service}: not found"
        if service == "accumulator":
            return "Read the policy's running totals"
        return f"Looked up the {service}"
    if kind == "task_created":
        return f"Waiting for a person: {title}"
    if kind == "task_answered":
        return f"{title} answered"
    if kind == "task_expired":
        return f"{title}: no answer in time"
    if kind == "wait_started":
        return f"Waiting for {data.get('waitingFor', 'a document')}"
    if kind == "wait_resolved":
        method = data.get("method")
        if method == "identifier":
            return "The awaited document arrived, matched by its identifier attribute"
        if method == "extracted":
            return "The awaited document arrived, matched by its extracted identifier"
        return "The awaited document arrived"
    if kind == "action_sent":
        if data.get("captured"):
            return f"Captured {title} (a test case sends nothing)"
        return f"Sent {title}"
    if kind == "agent_output":
        return f"A model drafted {title}"
    if kind == "accumulator_applied":
        return "Updated the policy's running totals"
    if kind == "verdict":
        label = data.get("label") or data.get("verdict", "")
        amount = data.get("amount") or {}
        if amount.get("value") is not None:
            return f"Verdict: {label}, {amount.get('value')} {amount.get('currency', '')}".rstrip()
        return f"Verdict: {label}"
    if kind in ("verdict_confirmed", "verdict_reversed"):
        who = (
            "the claim system"
            if (event.get("actor") or {}).get("kind") == "service"
            else "an administrator"
        )
        done = "confirmed" if kind == "verdict_confirmed" else "reversed"
        return f"Verdict {done} by {who}"
    if kind == "error":
        return f"Error in {title}: {data.get('code', 'unknown')}"
    return kind


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    """DynamoDB values back as JSON-friendly ones: integral Decimals to int, others kept."""
    if isinstance(value, Decimal):
        return (
            int(value)
            if value == value.to_integral_value() and "." not in str(value)
            else value
        )
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _dynamo(value: Any) -> Any:
    """JSON-ish values as DynamoDB accepts them: floats refused, empty strings kept."""
    if isinstance(value, float):
        raise CaseError(
            "a float reached the case store; amounts are decimal text or Decimal"
        )
    if isinstance(value, dict):
        return {k: _dynamo(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_dynamo(v) for v in value]
    return value


class CaseStore:
    """Reads and writes one case table."""

    def __init__(self, table: Any) -> None:
        self.table = table

    # --- writes ---------------------------------------------------------------

    def start_case(
        self,
        *,
        workflow: Mapping[str, Any],
        rule_set: Optional[Mapping[str, Any]],
        inputs: Mapping[str, Any],
        identifiers: Optional[Mapping[str, Any]],
        started_by: Mapping[str, str],
        idempotency_key: str = "",
        test: bool = False,
        workflow_name: str = "",
        calibration: Optional[Mapping[str, Any]] = None,
        expires_at: Optional[int] = None,
    ) -> tuple[dict[str, Any], bool]:
        """Create a case and its ``case_started`` event. Returns (case, created).

        ``workflow_name`` is recorded in the event's ``workflow`` for its summary only.

        ``calibration`` (``{runId, name}``) makes it a calibration run's case: it must be a
        test case with ``expires_at`` (epoch seconds), which every item of the case then
        carries as its time to live, and its identifiers are not indexed.

        A repeated ``idempotency_key`` returns the case it started first, with created
        False, provided the same principal started it; another principal's key is
        refused rather than revealing that case.
        """
        idents = normalize_identifiers(identifiers)
        if calibration is not None and (not test or not expires_at or idempotency_key):
            raise CaseError(
                "a calibration case is a test case with an expiry and no idempotency key"
            )
        if idempotency_key:
            existing = self.table.get_item(
                Key={"PK": f"IDEMP#{idempotency_key}", "SK": "IDEMP"}
            ).get("Item")
            if existing:
                case = self.get_case(existing["caseId"])
                if case["startedBy"] != dict(started_by):
                    raise CaseError("that idempotency key belongs to another caller")
                return case, False
        case_id = new_case_id()
        started_at = now_iso()
        if idempotency_key:
            from botocore.exceptions import ClientError

            try:
                self.table.put_item(
                    Item={
                        "PK": f"IDEMP#{idempotency_key}",
                        "SK": "IDEMP",
                        "caseId": case_id,
                    },
                    ConditionExpression="attribute_not_exists(PK)",
                )
            except ClientError as error:
                if (
                    error.response.get("Error", {}).get("Code")
                    == "ConditionalCheckFailedException"
                ):
                    return self.start_case(
                        workflow=workflow,
                        rule_set=rule_set,
                        inputs=inputs,
                        identifiers=identifiers,
                        started_by=started_by,
                        idempotency_key=idempotency_key,
                        test=test,
                        workflow_name=workflow_name,
                    )
                raise
        meta = {
            "PK": f"CASE#{case_id}",
            "SK": META,
            "caseId": case_id,
            "workflow": dict(workflow),
            "ruleSet": dict(rule_set) if rule_set else None,
            "status": "running",
            "identifiers": idents,
            "startedAt": started_at,
            "startedBy": dict(started_by),
            "test": bool(test),
            "seq": 0,
            "wfIndexPk": f"WF#{workflow['id']}",
            "wfIndexSk": f"{started_at}#{case_id}",
            "allIndexPk": ALL_INDEX_PK,
        }
        if calibration is not None:
            meta["calibration"] = {
                "runId": str(calibration["runId"]),
                "name": str(calibration["name"]),
            }
            meta["expiresAt"] = int(expires_at or 0)
        self.table.put_item(
            Item=_dynamo(meta), ConditionExpression="attribute_not_exists(PK)"
        )
        for key, value in idents.items() if calibration is None else ():
            self.table.put_item(
                Item={
                    "PK": ident_pk(key, value),
                    "SK": f"CASE#{case_id}",
                    "caseId": case_id,
                    "workflowId": workflow["id"],
                    "startedAt": started_at,
                }
            )
        self.append_event(
            case_id,
            "case_started",
            actor=started_by,
            output={
                "caseId": case_id,
                "workflow": {
                    **dict(workflow),
                    **({"name": workflow_name} if workflow_name else {}),
                },
                "ruleSet": dict(rule_set) if rule_set else None,
                "inputs": dict(inputs),
                "identifiers": idents,
            },
        )
        return self.get_case(case_id), True

    def append_event(
        self,
        case_id: str,
        event_type: str,
        *,
        actor: Mapping[str, str],
        step_id: str = "",
        title: str = "",
        inputs_used: Optional[Mapping[str, Any]] = None,
        output: Optional[Mapping[str, Any]] = None,
        ref: str = "",
    ) -> dict[str, Any]:
        """Append one event. The sequence number comes from an atomic counter on META, and
        the event is put only if its slot is empty, so the log is append-only."""
        if event_type not in EVENT_TYPES:
            raise CaseError(f"unknown event type {event_type!r}")
        from botocore.exceptions import ClientError

        try:
            updated = self.table.update_item(
                Key={"PK": f"CASE#{case_id}", "SK": META},
                UpdateExpression="ADD seq :one",
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeValues={":one": 1},
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                raise CaseNotFound(case_id) from error
            raise
        seq = int(updated["Attributes"]["seq"])
        event = {
            "PK": f"CASE#{case_id}",
            "SK": event_sk(seq),
            "seq": seq,
            "type": event_type,
            "stepId": step_id,
            "title": title,
            "at": now_iso(),
            "actor": dict(actor),
            "inputsUsed": dict(inputs_used or {}),
            "output": dict(output or {}),
            "ref": ref,
        }
        expires = updated["Attributes"].get("expiresAt")
        if expires is not None:
            # A calibration case: its events expire with it.
            event["expiresAt"] = int(expires)
        try:
            self.table.put_item(
                Item=_dynamo(event), ConditionExpression="attribute_not_exists(SK)"
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                raise ConcurrentEvent(
                    f"event slot {seq} of {case_id} is taken"
                ) from error
            raise
        return self._event_out(event)

    def append_event_once(
        self,
        case_id: str,
        event_type: str,
        *,
        marker: str,
        actor: Mapping[str, str],
        output: Optional[Mapping[str, Any]] = None,
        verdict_status: str = "",
        unless: str = "",
        attempts: int = 3,
    ) -> Optional[dict[str, Any]]:
        """Append one event at most once per case, keyed by ``marker``, a META attribute.

        The event, the sequence counter and the marker are written in one transaction,
        conditional on the counter not having moved and the marker being absent, so two
        concurrent callers cannot both record it and a crash cannot leave the marker
        without the event. Returns the event, or None when the marker was already set.
        ``verdict_status`` is also written into META's verdict summary as ``status``.
        ``unless`` names another marker that must be absent too; CaseError when it is set.
        Raises ConcurrentEvent when other events keep landing between the read and the
        write."""
        if event_type not in EVENT_TYPES:
            raise CaseError(f"unknown event type {event_type!r}")
        from botocore.exceptions import ClientError

        key = {"PK": f"CASE#{case_id}", "SK": META}
        for _ in range(max(1, attempts)):
            meta = self.table.get_item(Key=key, ConsistentRead=True).get("Item")
            if not meta:
                raise CaseNotFound(case_id)
            if meta.get(marker) is not None:
                return None
            if unless and meta.get(unless) is not None:
                raise CaseError(f"the case's {unless} is set")
            current = int(meta.get("seq") or 0)
            seq = current + 1
            at = now_iso()
            event = {
                "PK": f"CASE#{case_id}",
                "SK": event_sk(seq),
                "seq": seq,
                "type": event_type,
                "stepId": "",
                "title": "",
                "at": at,
                "actor": dict(actor),
                "inputsUsed": {},
                "output": dict(output or {}),
                "ref": "",
            }
            if meta.get("expiresAt") is not None:
                event["expiresAt"] = int(meta["expiresAt"])
            sets = ["seq = :next", "#m = :mark"]
            names = {"#m": marker}
            values: dict[str, Any] = {
                ":next": seq,
                ":mark": {"at": at, "by": dict(actor), "seq": seq},
            }
            if verdict_status and isinstance(meta.get("verdict"), Mapping):
                sets.append("verdict.#vs = :vs")
                names["#vs"] = "status"
                values[":vs"] = verdict_status
            condition = "attribute_not_exists(#m) AND " + (
                "seq = :seq" if "seq" in meta else "attribute_not_exists(seq)"
            )
            if unless:
                condition += " AND attribute_not_exists(#u)"
                names["#u"] = unless
            if "seq" in meta:
                values[":seq"] = current
            client = self.table.meta.client
            try:
                client.transact_write_items(
                    TransactItems=[
                        {
                            "Update": {
                                "TableName": self.table.name,
                                "Key": key,
                                "UpdateExpression": "SET " + ", ".join(sets),
                                "ConditionExpression": condition,
                                "ExpressionAttributeNames": names,
                                "ExpressionAttributeValues": _dynamo(values),
                            }
                        },
                        {
                            "Put": {
                                "TableName": self.table.name,
                                "Item": _dynamo(event),
                                "ConditionExpression": "attribute_not_exists(SK)",
                            }
                        },
                    ]
                )
            except ClientError as error:
                if (
                    error.response.get("Error", {}).get("Code")
                    != "TransactionCanceledException"
                ):
                    raise
                continue  # the counter moved, or the marker was set: read again
            return self._event_out(event)
        raise ConcurrentEvent(f"events of {case_id} kept landing; try again")

    def set_status(self, case_id: str, status: str, **fields: Any) -> None:
        if status not in CASE_STATUSES:
            raise CaseError(f"unknown status {status!r}")
        names = {"#s": "status"}
        values: dict[str, Any] = {":s": status}
        sets = ["#s = :s"]
        for index, (key, value) in enumerate(fields.items()):
            names[f"#f{index}"] = key
            values[f":f{index}"] = _dynamo(value)
            sets.append(f"#f{index} = :f{index}")
        self.table.update_item(
            Key={"PK": f"CASE#{case_id}", "SK": META},
            UpdateExpression="SET " + ", ".join(sets),
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    def update_meta(self, case_id: str, **fields: Any) -> None:
        """Set summary fields on META without touching its status."""
        if not fields:
            return
        names, values, sets = {}, {}, []
        for index, (key, value) in enumerate(fields.items()):
            names[f"#f{index}"] = key
            values[f":f{index}"] = _dynamo(value)
            sets.append(f"#f{index} = :f{index}")
        self.table.update_item(
            Key={"PK": f"CASE#{case_id}", "SK": META},
            UpdateExpression="SET " + ", ".join(sets),
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    # --- reads ----------------------------------------------------------------

    def get_case(self, case_id: str) -> dict[str, Any]:
        item = self.table.get_item(Key={"PK": f"CASE#{case_id}", "SK": META}).get(
            "Item"
        )
        if not item:
            raise CaseNotFound(case_id)
        return self._case_out(item)

    def events(
        self, case_id: str, *, at_seq: Optional[int] = None
    ) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        condition = Key("PK").eq(f"CASE#{case_id}")
        condition = condition & (
            Key("SK").between(event_sk(1), event_sk(at_seq))
            if at_seq is not None
            else Key("SK").begins_with(EVENT_PREFIX)
        )
        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": condition,
            "ConsistentRead": True,
        }
        while True:
            page = self.table.query(**kwargs)
            out.extend(self._event_out(item) for item in page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def case_state(
        self, case_id: str, *, at_seq: Optional[int] = None
    ) -> dict[str, Any]:
        self.get_case(case_id)
        events = self.events(case_id, at_seq=at_seq)
        return {
            "caseId": case_id,
            "atSeq": events[-1]["seq"] if events else 0,
            "context": fold(events),
            "events": events,
        }

    def list_cases(
        self,
        workflow_id: Optional[str],
        *,
        limit: int = 50,
        start_key: Optional[dict] = None,
        status: str = "",
    ) -> tuple[list[dict[str, Any]], Optional[dict]]:
        from boto3.dynamodb.conditions import Key

        # One workflow's cases, or every case when workflow_id is None.
        kwargs: dict[str, Any] = {
            "IndexName": WF_INDEX if workflow_id else ALL_INDEX,
            "KeyConditionExpression": (
                Key("wfIndexPk").eq(f"WF#{workflow_id}")
                if workflow_id
                else Key("allIndexPk").eq(ALL_INDEX_PK)
            ),
            "ScanIndexForward": False,
            "Limit": max(1, min(limit, 100)),
        }
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        page = self.table.query(**kwargs)
        # The index projects keys only: the case id is the table key's suffix.
        cases = [
            self.get_case(item["PK"].removeprefix("CASE#"))
            for item in page.get("Items", [])
        ]
        # The status is read from the cases: DynamoDB refuses a filter on an attribute a
        # keys-only index doesn't project. As with a filter, a page can hold fewer than limit.
        if status:
            cases = [c for c in cases if c.get("status") == status]
        return cases, page.get("LastEvaluatedKey")

    def search(self, key: str, value: str, *, limit: int = 50) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        ((key, value),) = normalize_identifiers({key: value}).items()
        page = self.table.query(
            KeyConditionExpression=Key("PK").eq(ident_pk(key, value)),
            Limit=max(1, min(limit, 100)),
        )
        return [self.get_case(item["caseId"]) for item in page.get("Items", [])]

    # --- shapes ---------------------------------------------------------------

    @staticmethod
    def _case_out(item: Mapping[str, Any]) -> dict[str, Any]:
        item = _plain(dict(item))
        return {
            "caseId": item["caseId"],
            "workflow": item.get("workflow") or {},
            "ruleSet": item.get("ruleSet"),
            "status": item.get("status", ""),
            "identifiers": item.get("identifiers") or {},
            "startedAt": item.get("startedAt", ""),
            "closedAt": item.get("closedAt"),
            "startedBy": item.get("startedBy") or {},
            "test": bool(item.get("test")),
            "verdict": item.get("verdict"),
            "waitingOn": item.get("waitingOn"),
            "executionArn": item.get("executionArn"),
            "lastSeq": int(item.get("seq") or 0),
            "calibration": item.get("calibration"),
        }

    @staticmethod
    def _event_out(item: Mapping[str, Any]) -> dict[str, Any]:
        item = _plain(dict(item))
        event = {
            "seq": int(item["seq"]),
            "type": item["type"],
            "stepId": item.get("stepId", ""),
            "title": item.get("title", ""),
            "at": item.get("at", ""),
            "actor": item.get("actor") or {},
            "inputsUsed": item.get("inputsUsed") or {},
            "output": item.get("output") or {},
            "ref": item.get("ref", ""),
        }
        event["summary"] = summarize(event)
        return event
