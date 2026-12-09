# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Case-level human tasks: their ids and tokens, the content a task shows, and the
tasks the case table kept before review items.

A ``human_task`` step waits for a person. Its state is a ``.waitForTaskToken`` Lambda
task: the step function puts the task's review item in the host's review queues, keeps
the task token here and returns, and the item's result resumes the execution
(``documents.resume_task``). The design is in ``docs/workflows-design.md`` ("Human
tasks").

Items in ``CasesTable``, in the case's own partition:

* ``CASE#<caseId>`` / ``TASKTOKEN#<stepId>``: the Step Functions task token, with the
  sequence of the ``task_created`` event it belongs to. It carries no index keys and no
  API view reads it, so no response can include it. The resume takes it.
* ``CASE#<caseId>`` / ``TASK#<stepId>``: a task a step wrote before review items, which
  the Workflow API's task operations still work. ``taskIndexPk`` (``TASKS#<status>``)
  and ``taskIndexSk`` (``<createdAt>#<caseId>#<stepId>``) key the ``Tasks`` index that
  ``listTasks`` reads, newest first per status.

A step that runs again (a definition may loop back to it) has a new ``task_created``
event, whose ``seq`` is part of the task id, so an id issued for the earlier visit no
longer resolves.

Questionnaires and answers are the host review queues' (``review_queues.questionnaire``
and ``review_queues.results``): the same document format, the same answer checks, the
same result shape. Nothing here copies them.

Answers, content and identifiers are case data: nothing in this module logs them.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import logging
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any, Optional

from .cases import CaseError, _dynamo, _plain, now_iso

logger = logging.getLogger(__name__)

TASK_PREFIX = "TASK#"
TOKEN_PREFIX = "TASKTOKEN#"
TASK_INDEX = "Tasks"
TASK_STATUSES = ("open", "claimed", "answered", "expired")
#: The statuses ``listTasks`` reads when it is given none: the tasks a person can work.
LIVE_STATUSES = ("open", "claimed")
#: The largest content a task holds, as compact UTF-8 JSON. The task item also holds
#: the result, and a DynamoDB item is at most 400 KB.
MAX_CONTENT_BYTES = 200 * 1024
#: The longest edited draft text ``answerTask`` accepts, per draft part.
MAX_DRAFT_CHARS = 20000


class TaskError(ValueError):
    """A task request the store cannot carry out as given."""


class TaskNotFound(LookupError):
    """No task with that id (or not one the caller may see)."""


class TaskConflict(RuntimeError):
    """The task is not in a state that allows the request."""


# ---------------------------------------------------------------------------
# Ids, times, keys
# ---------------------------------------------------------------------------


def task_id(case_id: str, step_id: str, seq: int) -> str:
    """An opaque task id: the case, the step and its ``task_created`` sequence."""
    raw = json.dumps([case_id, step_id, int(seq)], separators=(",", ":"))
    return "tk-" + base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def parse_task_id(value: Any) -> tuple[str, str, int]:
    """(caseId, stepId, seq) of a task id. Raises ``TaskNotFound`` for anything else,
    so a malformed id and an unknown one answer alike."""
    if not isinstance(value, str) or not value.startswith("tk-") or len(value) > 300:
        raise TaskNotFound("no such task")
    body = value[3:]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
        case_id, step_id, seq = json.loads(raw)
    except (ValueError, TypeError, UnicodeDecodeError):
        raise TaskNotFound("no such task") from None
    if not (
        isinstance(case_id, str)
        and isinstance(step_id, str)
        and isinstance(seq, int)
        and not isinstance(seq, bool)
    ):
        raise TaskNotFound("no such task")
    return case_id, step_id, seq


def _iso_after(start: str, seconds: int) -> str:
    base = dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
    return (
        (base + dt.timedelta(seconds=int(seconds)))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _key(case_id: str, step_id: str, prefix: str = TASK_PREFIX) -> dict[str, str]:
    return {"PK": f"CASE#{case_id}", "SK": f"{prefix}{step_id}"}


def _condition_failed(error: Any) -> bool:
    return (
        getattr(error, "response", {}).get("Error", {}).get("Code")
        == "ConditionalCheckFailedException"
    )


def _storable(value: Any) -> Any:
    """JSONata output as DynamoDB takes it: a binary float becomes a Decimal."""
    if isinstance(value, float):
        if value != value or abs(value) == float("inf"):
            return str(value)
        return Decimal(repr(value))
    if isinstance(value, Mapping):
        return {str(k): _storable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_storable(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Content parts
# ---------------------------------------------------------------------------


def content_parts(
    value: Any, declared: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """The parts a task shows, from its step's ``context`` value, and the part types
    left out because the task type does not declare them.

    ``value`` is either a list of parts (each an object with a ``type``: either
    ``{type, data}``, or the part's fields beside its ``type``, as the consumer's task
    view writes them) or an object keyed by part type. Each part is ``{type, data}``.
    A list keeps its order; an object is read in the task type's declared order.
    """
    if value is None:
        return [], []
    parts: list[dict[str, Any]] = []
    dropped: list[str] = []
    if isinstance(value, Mapping):
        for name in value:
            if name not in declared:
                dropped.append(str(name))
        for name in declared:
            if name in value:
                parts.append({"type": name, "data": value[name]})
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if not isinstance(item, Mapping) or not isinstance(item.get("type"), str):
                raise TaskError(f"content part {index} is not an object with a type")
            name = item["type"]
            if name not in declared:
                dropped.append(name)
                continue
            if set(item) == {"type", "data"}:
                data = item["data"]
            else:
                data = {k: v for k, v in item.items() if k != "type"}
            parts.append({"type": name, "data": data})
    else:
        raise TaskError("the task's context did not evaluate to a list or an object")
    size = len(json.dumps(parts, default=str, separators=(",", ":")).encode())
    if size > MAX_CONTENT_BYTES:
        raise TaskError(
            f"the task's content is {size} bytes; at most {MAX_CONTENT_BYTES} are kept"
        )
    return parts, sorted(set(dropped))


def editable_drafts(parts: list[Mapping[str, Any]]) -> set[str]:
    """Names of the ``draft`` parts a person may edit."""
    out = set()
    for part in parts:
        data = part.get("data")
        if part.get("type") == "draft" and isinstance(data, Mapping):
            if data.get("editable") and isinstance(data.get("name"), str):
                out.add(data["name"])
    return out


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class TaskStore:
    """Reads and writes the tasks in one case table."""

    def __init__(self, table: Any) -> None:
        self.table = table

    # --- the step function's side ----------------------------------------------

    def create(
        self,
        *,
        case_id: str,
        step_id: str,
        seq: int,
        workflow: Mapping[str, Any],
        task_type: str,
        title: str,
        queue: str,
        content: list[dict[str, Any]],
        questionnaire: Mapping[str, Any],
        timeout_seconds: int,
        sla_seconds: Optional[int],
        token: str,
        test: bool = False,
    ) -> dict[str, Any]:
        """Write a new task and its token. Replaces the step's earlier task only when
        that one has finished (answered or expired)."""
        from botocore.exceptions import ClientError

        created = now_iso()
        item = {
            **_key(case_id, step_id),
            "kind": "task",
            "taskId": task_id(case_id, step_id, seq),
            "caseId": case_id,
            "stepId": step_id,
            "seq": int(seq),
            "workflow": dict(workflow),
            "taskType": task_type,
            "title": title,
            "queue": queue,
            "content": _storable(content),
            "questionnaire": _storable(dict(questionnaire)),
            "status": "open",
            "claimedBy": None,
            "claimedAt": None,
            "createdAt": created,
            "dueAt": _iso_after(created, sla_seconds) if sla_seconds else None,
            # Not "expiresAt": that is the case table's TTL attribute.
            "timeoutAt": _iso_after(created, timeout_seconds),
            "test": bool(test),
            "version": 1,
            "taskIndexPk": "TASKS#open",
            "taskIndexSk": f"{created}#{case_id}#{step_id}",
        }
        try:
            self.table.put_item(
                Item=_dynamo(item),
                ConditionExpression=(
                    "attribute_not_exists(PK) OR #s IN (:answered, :expired)"
                ),
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":answered": "answered",
                    ":expired": "expired",
                },
            )
        except ClientError as error:
            if _condition_failed(error):
                raise TaskConflict(
                    f"step {step_id} of case {case_id} already has a live task"
                ) from error
            raise
        self.put_token(case_id, step_id, seq, token)
        return self._out(item)

    def put_token(self, case_id: str, step_id: str, seq: int, token: str) -> None:
        self.table.put_item(
            Item={
                **_key(case_id, step_id, TOKEN_PREFIX),
                "kind": "taskToken",
                "seq": int(seq),
                "token": token,
            }
        )

    def token(self, case_id: str, step_id: str, seq: int) -> Optional[str]:
        """The task token of the task created at ``seq``; None once replaced."""
        item = self.table.get_item(
            Key=_key(case_id, step_id, TOKEN_PREFIX), ConsistentRead=True
        ).get("Item")
        if not item or int(item.get("seq") or 0) != int(seq):
            return None
        return str(item.get("token") or "") or None

    def take_token(self, case_id: str, step_id: str, seq: int) -> Optional[str]:
        """Delete and return the task token of the task created at ``seq``, so one
        caller alone resumes its step; None once taken or replaced."""
        from botocore.exceptions import ClientError

        try:
            taken = self.table.delete_item(
                Key=_key(case_id, step_id, TOKEN_PREFIX),
                ConditionExpression="#q = :seq",
                ExpressionAttributeNames={"#q": "seq"},
                ExpressionAttributeValues={":seq": int(seq)},
                ReturnValues="ALL_OLD",
            )
        except ClientError as error:
            if _condition_failed(error):
                return None
            raise
        return str(taken["Attributes"].get("token") or "") or None

    def live_task(self, case_id: str, step_id: str) -> Optional[dict[str, Any]]:
        """The step's open or claimed task, if it has one."""
        item = self._item(case_id, step_id)
        if item and item.get("status") in LIVE_STATUSES:
            return self._out(item)
        return None

    def case_tasks(self, case_id: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        page = self.table.query(
            KeyConditionExpression=Key("PK").eq(f"CASE#{case_id}")
            & Key("SK").begins_with(TASK_PREFIX),
            ConsistentRead=True,
        )
        return [self._out(item) for item in page.get("Items", [])]

    # --- reads ------------------------------------------------------------------

    def _item(self, case_id: str, step_id: str) -> Optional[dict[str, Any]]:
        return self.table.get_item(Key=_key(case_id, step_id), ConsistentRead=True).get(
            "Item"
        )

    def get(self, value: str, *, now: Optional[str] = None) -> dict[str, Any]:
        """The task with this id, expired first when its time has passed."""
        case_id, step_id, seq = parse_task_id(value)
        item = self._item(case_id, step_id)
        if not item or int(item.get("seq") or 0) != seq:
            raise TaskNotFound("no such task")
        return self._lazily_expired(self._out(item), now=now)

    def list(
        self,
        *,
        statuses: tuple[str, ...],
        queue: str = "",
        claimed_by: str = "",
        limit: int = 50,
        start: Optional[Mapping[str, Any]] = None,
    ) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
        """Tasks with the given statuses, newest first within each status, with the
        position to continue from. ``start`` and the position returned are
        ``{"i": <status index>, "k": <index key>}``."""
        from boto3.dynamodb.conditions import Attr, Key

        limit = max(1, min(int(limit), 100))
        index = int((start or {}).get("i") or 0)
        key = (start or {}).get("k")
        items: list[dict[str, Any]] = []
        while index < len(statuses) and len(items) < limit:
            kwargs: dict[str, Any] = {
                "IndexName": TASK_INDEX,
                "KeyConditionExpression": Key("taskIndexPk").eq(
                    f"TASKS#{statuses[index]}"
                ),
                "ScanIndexForward": False,
                "Limit": limit - len(items),
            }
            condition = None
            if queue:
                condition = Attr("queue").eq(queue)
            if claimed_by:
                mine = Attr("claimedBy.id").eq(claimed_by)
                condition = mine if condition is None else condition & mine
            if condition is not None:
                kwargs["FilterExpression"] = condition
            if key:
                kwargs["ExclusiveStartKey"] = key
            page = self.table.query(**kwargs)
            items.extend(self._out(item) for item in page.get("Items", []))
            key = page.get("LastEvaluatedKey")
            if not key:
                index += 1
        position = {"i": index, "k": key} if index < len(statuses) else None
        now = now_iso()
        return [self._lazily_expired(t, now=now) for t in items], position

    # --- transitions --------------------------------------------------------------

    def _transition(
        self,
        task: Mapping[str, Any],
        status: str,
        *,
        expect: tuple[str, ...],
        sets: Optional[Mapping[str, Any]] = None,
        claimed_by: Any = "unchanged",
    ) -> dict[str, Any]:
        """Move a task to ``status`` if it is still in one of ``expect`` at the version
        the caller read. Raises ``TaskConflict`` when another writer moved it first."""
        from botocore.exceptions import ClientError

        names = {"#s": "status", "#v": "version", "#ip": "taskIndexPk", "#q": "seq"}
        values: dict[str, Any] = {
            ":s": status,
            ":ip": f"TASKS#{status}",
            ":v": int(task["version"]),
            ":one": 1,
        }
        updates = ["#s = :s", "#ip = :ip", "#v = #v + :one"]
        fields = dict(sets or {})
        if claimed_by != "unchanged":
            fields["claimedBy"] = claimed_by
        for index, (name, value) in enumerate(fields.items()):
            names[f"#f{index}"] = name
            values[f":f{index}"] = _dynamo(_storable(value))
            updates.append(f"#f{index} = :f{index}")
        expected = []
        for index, state in enumerate(expect):
            values[f":e{index}"] = state
            expected.append(f":e{index}")
        try:
            updated = self.table.update_item(
                Key=_key(task["caseId"], task["stepId"]),
                UpdateExpression="SET " + ", ".join(updates),
                ConditionExpression=(
                    f"#v = :v AND #s IN ({', '.join(expected)}) AND #q = :seq"
                ),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues={**values, ":seq": int(task["seq"])},
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if _condition_failed(error):
                raise TaskConflict(
                    "the task changed while this request was made; read it again"
                ) from error
            raise
        return self._out(updated["Attributes"])

    def claim(self, task: Mapping[str, Any], who: Mapping[str, str]) -> dict[str, Any]:
        return self._transition(
            task,
            "claimed",
            expect=(task["status"],),
            sets={"claimedAt": now_iso()},
            claimed_by=dict(who),
        )

    def release(self, task: Mapping[str, Any]) -> dict[str, Any]:
        return self._transition(
            task,
            "open",
            expect=("claimed",),
            sets={"claimedAt": None},
            claimed_by=None,
        )

    def answer(
        self, task: Mapping[str, Any], result: Mapping[str, Any], output: Any
    ) -> dict[str, Any]:
        return self._transition(
            task,
            "answered",
            expect=(task["status"],),
            sets={
                "result": dict(result),
                "output": output,
                "answeredAt": output["answeredAt"],
            },
        )

    def reopen(self, task: Mapping[str, Any], previous: str) -> dict[str, Any]:
        """Undo ``answer`` when the execution could not be told (a transient error)."""
        return self._transition(
            task,
            previous,
            expect=("answered",),
            sets={"result": None, "output": None, "answeredAt": None},
        )

    def expire(
        self, case_id: str, step_id: str, *, reason: str
    ) -> Optional[dict[str, Any]]:
        """Mark the step's task expired unless it is answered. None when there is no
        live task. A concurrent writer is retried once, then left to win."""
        for _ in range(2):
            item = self._item(case_id, step_id)
            if not item or item.get("status") not in LIVE_STATUSES:
                return None
            task = self._out(item)
            try:
                return self._transition(
                    task,
                    "expired",
                    expect=(task["status"],),
                    sets={"expiredAt": now_iso(), "expiryReason": reason[:200]},
                )
            except TaskConflict:
                continue
        return None

    def expire_answered(self, task: Mapping[str, Any], *, reason: str) -> dict:
        """An answer the execution refused (it had already timed out or ended): the
        task is expired and keeps no result."""
        return self._transition(
            task,
            "expired",
            expect=("answered",),
            sets={
                "expiredAt": now_iso(),
                "expiryReason": reason[:200],
                "result": None,
                "output": None,
                "answeredAt": None,
            },
        )

    def _lazily_expired(
        self, task: dict[str, Any], *, now: Optional[str] = None
    ) -> dict[str, Any]:
        """A live task whose expiry has passed is written as expired when it is read:
        the execution has timed out it, or is about to."""
        now = now or now_iso()
        if task["status"] in LIVE_STATUSES and (task.get("expiresAt") or "") <= now:
            try:
                return self._transition(
                    task,
                    "expired",
                    expect=(task["status"],),
                    sets={"expiredAt": now, "expiryReason": "the task's time passed"},
                )
            except TaskConflict:
                fresh = self._item(task["caseId"], task["stepId"])
                return self._out(fresh) if fresh else task
        return task

    # --- shape --------------------------------------------------------------------

    @staticmethod
    def _out(item: Mapping[str, Any]) -> dict[str, Any]:
        plain: dict[str, Any] = _plain(dict(item))
        if plain.get("kind") != "task":
            raise CaseError("not a task item")
        plain["expiresAt"] = plain.get("timeoutAt")
        return {
            k: plain.get(k)
            for k in (
                "taskId",
                "caseId",
                "stepId",
                "seq",
                "workflow",
                "taskType",
                "title",
                "queue",
                "content",
                "questionnaire",
                "status",
                "claimedBy",
                "claimedAt",
                "createdAt",
                "dueAt",
                "expiresAt",
                "answeredAt",
                "expiredAt",
                "expiryReason",
                "result",
                "output",
                "test",
                "version",
            )
        }


def task_view(task: Mapping[str, Any], *, now: Optional[str] = None) -> dict[str, Any]:
    """A task as the API returns it. Never includes the task token, which is not on
    the task item at all."""
    now = now or now_iso()
    claimed = task.get("claimedBy") or None
    view = {
        "taskId": task["taskId"],
        "caseId": task["caseId"],
        "stepId": task["stepId"],
        "workflow": task.get("workflow") or {},
        "taskType": task["taskType"],
        "title": task.get("title") or "",
        "queue": task.get("queue") or "",
        "status": task["status"],
        "createdAt": task.get("createdAt") or "",
        "dueAt": task.get("dueAt"),
        "expiresAt": task.get("expiresAt"),
        "overdue": bool(
            task["status"] in LIVE_STATUSES
            and task.get("dueAt")
            and str(task["dueAt"]) <= now
        ),
        "claimedBy": (claimed.get("email") or claimed.get("id")) if claimed else None,
        "claimedAt": task.get("claimedAt"),
        "content": task.get("content") or [],
        "questionnaire": task.get("questionnaire") or {},
        "test": bool(task.get("test")),
    }
    if task["status"] == "answered":
        view["answeredAt"] = task.get("answeredAt")
        view["result"] = task.get("result")
    if task["status"] == "expired":
        view["expiredAt"] = task.get("expiredAt")
        view["expiryReason"] = task.get("expiryReason")
    return view


def live_tasks(events: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The ``task_created`` events of a case's tasks that still wait, one per step: a
    later ``task_answered`` or ``task_expired`` of the step ends its task."""
    waiting: dict[str, Mapping[str, Any]] = {}
    for event in events:
        if event["type"] == "task_created":
            waiting[event["stepId"]] = event
        elif event["type"] in ("task_answered", "task_expired"):
            waiting.pop(event["stepId"], None)
    return list(waiting.values())


def waiting_on_task(task: Mapping[str, Any]) -> dict[str, Any]:
    """The case's ``waitingOn`` while ``task`` waits: the same shape a waiting document
    step uses, with the task's deadline as ISO-8601 text."""
    return {
        "kind": "human_task",
        "stepId": task.get("stepId") or "",
        "since": task.get("createdAt") or "",
        "expiresAt": task.get("expiresAt") or task.get("timeoutAt") or "",
    }
