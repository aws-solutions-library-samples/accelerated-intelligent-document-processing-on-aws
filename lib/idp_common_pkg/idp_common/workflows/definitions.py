# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The definition store: workflows and rule sets, each with numbered revisions.

``WorkflowsTable`` holds, per workflow (``WF#<id>``) and per rule set (``RS#<id>``):

* ``META``: name, description, the live (approved) revision and the open draft, if any,
  and for a rule set the ``policyForm`` its latest draft names;
* ``REV#<n:08d>``: one revision. A draft is replaced in place until it is activated,
  and replacing it drops its ``compiled`` record; an approved (activated) or retired
  revision's document is never changed again.

Every write validates the document with ``models.parse_definition`` or
``models.parse_rule_set`` first. A draft with problems is still stored, with its
problems, so an author can save work in progress; it does not compile until it has none.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Optional

from pydantic import ValidationError

from .cases import now_iso
from .issues import Issue, as_posted, schema_issue
from .models import (
    ID_PATTERN,
    RuleSet,
    WorkflowDefinition,
    WorkflowFormatError,
    definition_issues,
    field_names_by_alias,
    rule_set_issues,
)

KINDS = {"workflow": "WF", "ruleSet": "RS"}
MAX_DOCUMENT_CHARS = 350 * 1024
SOURCES = ("manual", "designer", "import")


class DefinitionError(ValueError):
    """A request the definition store cannot carry out as given."""


class DefinitionNotFound(LookupError):
    pass


class DefinitionConflict(RuntimeError):
    """A concurrent change, or a revision that is not in the state the request needs."""


def rev_sk(revision: int) -> str:
    return f"REV#{revision:08d}"


def issues_of(
    kind: str, document: Mapping[str, Any]
) -> tuple[Optional[str], list[Issue]]:
    """(id, issues) for a document of ``kind``. The id is None when it cannot be read.

    One issue per problem, in ``problems_of``'s order, each with a JSON Pointer into
    ``document`` as posted (see ``issues``)."""
    model = WorkflowDefinition if kind == "workflow" else RuleSet
    try:
        parsed = model.model_validate(document)
    except ValidationError as error:
        issues = [
            schema_issue(
                document,
                item,
                f"{'/'.join(str(p) for p in item['loc']) or '(document)'}: {item['msg']}",
            )
            for item in error.errors()
        ]
        raw_id = document.get("id") if isinstance(document, Mapping) else None
        ok_id = (
            raw_id if isinstance(raw_id, str) and re.match(ID_PATTERN, raw_id) else None
        )
        return ok_id, issues
    found = (
        definition_issues(parsed)  # type: ignore[arg-type]
        if kind == "workflow"
        else rule_set_issues(parsed)  # type: ignore[arg-type]
    )
    names = field_names_by_alias()
    return parsed.id, [
        replace(issue, path=as_posted(document, issue.path, names)) for issue in found
    ]


def problems_of(
    kind: str, document: Mapping[str, Any]
) -> tuple[Optional[str], list[str]]:
    """(id, problems) for a document of ``kind``. The id is None when it cannot be read."""
    item_id, issues = issues_of(kind, document)
    return item_id, [issue.message for issue in issues]


def flatten_steps(definition: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The steps of a definition as one list for a flow diagram.

    ``next`` holds every step a step can transfer to (its successor in the list when it
    names none), ``cases`` a switch's branches, and fork branches are listed after their
    fork with ``parent`` set.
    """
    out: list[dict[str, Any]] = []

    def walk(
        steps: list[Mapping[str, Any]], parent: str = "", branch: str = ""
    ) -> None:
        for index, step in enumerate(steps):
            successor = steps[index + 1]["id"] if index + 1 < len(steps) else ""
            nexts = []
            if step.get("type") not in ("verdict", "switch"):
                nexts.append(step.get("next") or successor)
            for field in ("onError", "onTimeout", "onRefer", "onNotFound"):
                if step.get(field):
                    nexts.append(step[field])
            cases = [
                {"name": c["name"], "then": c["then"]} for c in step.get("cases") or []
            ]
            if step.get("type") == "switch":
                nexts.extend(c["then"] for c in cases)
                if step.get("default"):
                    nexts.append(step["default"])
            out.append(
                {
                    "id": step["id"],
                    "kind": step.get("type", ""),
                    "title": step.get("title") or step["id"],
                    "next": [n for n in dict.fromkeys(nexts) if n],
                    "cases": cases,
                    "default": step.get("default", ""),
                    "cite": list(step.get("cite") or []),
                    "parent": parent,
                    "branch": branch,
                }
            )
            for fork_branch in step.get("branches") or []:
                walk(
                    fork_branch.get("steps") or [],
                    step["id"],
                    fork_branch.get("name", ""),
                )

    walk(list(definition.get("steps") or []))
    return out


def unreachable_steps(definition: Mapping[str, Any]) -> list[str]:
    """Ids of the steps no path reaches from the first step or the definition's
    ``refer`` step, in ``flatten_steps`` order. A fork reaches the first step of each of
    its branches."""
    steps = flatten_steps(definition)
    by_id = {step["id"]: step for step in steps}
    branch_starts: dict[str, dict[str, str]] = {}  # fork id -> branch -> first step
    for step in steps:
        if step["parent"]:
            branch_starts.setdefault(step["parent"], {}).setdefault(
                step["branch"], step["id"]
            )
    pending = [step["id"] for step in steps[:1]] + [str(definition.get("refer") or "")]
    reached: set[str] = set()
    while pending:
        step_id = pending.pop()
        if step_id in reached or step_id not in by_id:
            continue
        reached.add(step_id)
        pending.extend(by_id[step_id]["next"])
        pending.extend(branch_starts.get(step_id, {}).values())
    return [step["id"] for step in steps if step["id"] not in reached]


class DefinitionStore:
    def __init__(self, table: Any) -> None:
        self.table = table

    def _meta(self, kind: str, item_id: str) -> Optional[dict[str, Any]]:
        return self.table.get_item(
            Key={"PK": f"{KINDS[kind]}#{item_id}", "SK": "META"}
        ).get("Item")

    def put_draft(
        self,
        kind: str,
        document: Mapping[str, Any],
        *,
        author: Mapping[str, str],
        source: str = "manual",
        report: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        """Store ``document`` as the open draft of its workflow or rule set."""
        if kind not in KINDS:
            raise DefinitionError(f"unknown kind {kind!r}")
        if source not in SOURCES:
            raise DefinitionError(f"source must be one of {', '.join(SOURCES)}")
        if not isinstance(document, Mapping):
            raise DefinitionError(f"the {kind} must be a JSON object")
        text = json.dumps(document, separators=(",", ":"), ensure_ascii=False)
        report_text = json.dumps(
            report or {}, separators=(",", ":"), ensure_ascii=False
        )
        if len(text) + len(report_text) > MAX_DOCUMENT_CHARS:
            raise DefinitionError(
                f"the {kind} and its report exceed {MAX_DOCUMENT_CHARS} characters"
            )
        item_id, issues = issues_of(kind, document)
        problems = [issue.message for issue in issues]
        if item_id is None:
            raise DefinitionError(
                f"the {kind} has no usable id: " + "; ".join(problems[:5])
            )
        pk = f"{KINDS[kind]}#{item_id}"
        now = now_iso()
        meta = self._meta(kind, item_id)
        if meta and meta.get("draftRevision"):
            revision = int(meta["draftRevision"])
        else:
            revision = int((meta or {}).get("lastRevision") or 0) + 1
        from botocore.exceptions import ClientError

        extra_set, extra_values = "", {}
        if kind == "ruleSet":
            extra_set = ", policyForm = :form"
            extra_values = {":form": str(document.get("policyForm") or "")}
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": "META"},
                UpdateExpression=(
                    "SET #id = :id, #kind = :kind, draftRevision = :rev, lastRevision = :rev, "
                    "updatedAt = :now, #name = :name, description = :desc, "
                    "createdAt = if_not_exists(createdAt, :now)" + extra_set
                ),
                ConditionExpression=(
                    "attribute_not_exists(PK) OR attribute_not_exists(draftRevision) "
                    "OR draftRevision = :rev"
                ),
                ExpressionAttributeNames={
                    "#id": "id",
                    "#kind": "kind",
                    "#name": "name",
                },
                ExpressionAttributeValues={
                    ":id": item_id,
                    ":kind": kind,
                    ":rev": revision,
                    ":now": now,
                    ":name": str(
                        document.get("name") or document.get("policyForm") or item_id
                    ),
                    ":desc": str(document.get("description") or ""),
                    **extra_values,
                },
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                raise DefinitionConflict(
                    f"the draft of {item_id!r} changed concurrently"
                ) from error
            raise
        item = {
            "PK": pk,
            "SK": rev_sk(revision),
            "id": item_id,
            "kind": kind,
            "revision": revision,
            "status": "draft",
            "source": source,
            "author": dict(author),
            "document": text,
            "report": report_text,
            "problems": problems,
            "updatedAt": now,
            "parentRevision": int((meta or {}).get("liveRevision") or 0),
        }
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) OR #s = :draft",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":draft": "draft"},
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                raise DefinitionConflict(
                    f"revision {revision} of {item_id!r} is no longer a draft"
                ) from error
            raise
        # The issues are computed with the problems and returned, not stored: a stored
        # revision carries problems only (see validate_document_issues).
        return {
            **self._revision_out(item),
            "issues": [issue.to_dict() for issue in issues],
        }

    def get(self, kind: str, item_id: str) -> dict[str, Any]:
        meta = self._meta(kind, item_id)
        if not meta:
            raise DefinitionNotFound(f"{kind} {item_id!r}")
        from boto3.dynamodb.conditions import Key

        page = self.table.query(
            KeyConditionExpression=Key("PK").eq(f"{KINDS[kind]}#{item_id}")
            & Key("SK").begins_with("REV#"),
            ProjectionExpression="revision, #s, #src, updatedAt, author",
            ExpressionAttributeNames={"#s": "status", "#src": "source"},
        )
        return {
            **self._meta_out(kind, meta),
            "revisions": [
                {
                    "revision": int(r["revision"]),
                    "status": r["status"],
                    "source": r.get("source", ""),
                    "updatedAt": r.get("updatedAt", ""),
                }
                for r in page.get("Items", [])
            ],
        }

    def get_revision(
        self, kind: str, item_id: str, revision: Optional[int] = None
    ) -> dict[str, Any]:
        if revision is None:
            meta = self._meta(kind, item_id) or {}
            revision = int(meta.get("liveRevision") or meta.get("draftRevision") or 0)
        item = (
            self.table.get_item(
                Key={"PK": f"{KINDS[kind]}#{item_id}", "SK": rev_sk(int(revision))}
            ).get("Item")
            if revision
            else None
        )
        if not item:
            raise DefinitionNotFound(f"{kind} {item_id!r} revision {revision}")
        return self._revision_out(item, with_document=True)

    def list(self, kind: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Attr

        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "FilterExpression": Attr("SK").eq("META") & Attr("kind").eq(kind)
        }
        while True:
            page = self.table.scan(**kwargs)
            items.extend(page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return sorted((self._meta_out(kind, m) for m in items), key=lambda m: m["id"])

    @staticmethod
    def _meta_out(kind: str, meta: Mapping[str, Any]) -> dict[str, Any]:
        out = {
            "id": meta["id"],
            "kind": kind,
            "name": meta.get("name", meta["id"]),
            "description": meta.get("description", ""),
            "liveRevision": int(meta.get("liveRevision") or 0) or None,
            "draftRevision": int(meta.get("draftRevision") or 0) or None,
            "updatedAt": meta.get("updatedAt", ""),
        }
        if kind == "ruleSet":
            out["policyForm"] = meta.get("policyForm", "")
        return out

    def record_compile(
        self,
        kind: str,
        item_id: str,
        revision: int,
        compiled: Mapping[str, Any],
        *,
        expected_updated_at: str,
        state_machine_arn: Optional[str] = None,
    ) -> dict[str, Any]:
        """Record a compile of a draft (``compileRevision``) and the state machine it
        built, or none. Conditional on the revision still being the draft that was
        compiled, so a result never describes a later text."""
        from botocore.exceptions import ClientError

        try:
            self.table.update_item(
                Key={"PK": f"{KINDS[kind]}#{item_id}", "SK": rev_sk(revision)},
                UpdateExpression="SET compiled = :c"
                + (
                    ", stateMachineArn = :arn"
                    if state_machine_arn
                    else " REMOVE stateMachineArn"
                ),
                ConditionExpression="#s = :draft AND updatedAt = :seen",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":c": json.dumps(
                        compiled, separators=(",", ":"), ensure_ascii=False
                    ),
                    ":draft": "draft",
                    ":seen": expected_updated_at,
                    **({":arn": state_machine_arn} if state_machine_arn else {}),
                },
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                raise DefinitionConflict(
                    f"revision {revision} of {item_id!r} changed while it was compiled; "
                    "compile it again"
                ) from error
            raise
        return self.get_revision(kind, item_id, revision)

    def approve(
        self,
        kind: str,
        item_id: str,
        revision: int,
        *,
        approver: Mapping[str, str],
        expected_updated_at: str,
        checks: Optional[Mapping[str, Any]] = None,
        approved_bindings: Optional[Mapping[str, Any]] = None,
        triggers: Optional[Mapping[str, Any]] = None,
        previous_triggers: Optional[Mapping[str, Any]] = None,
        trigger_entries: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Mark a draft approved and make it live, in one transaction, recording
        ``activated: {at, by, checks}`` (``checks``: what it was activated with).

        ``approved_bindings`` (``{targetId: {kind, arn}}``) is the allowlist the step
        function checks an action's target against; it is written once, here.

        ``triggers`` is the workflow's new META ``triggers`` record, and
        ``trigger_entries`` the claim items that move to it (``triggers.TriggerPlan``),
        written in the same transaction and conditional on META still holding
        ``previous_triggers`` (the record the plan was made from), so the claims and
        the record never disagree. None leaves both alone.

        Conditional on the revision still being the draft it was when the caller read it
        (status ``draft``, the same ``updatedAt``) and on META still pointing its draft at
        it, so two activations cannot both win and an edit made after the caller compiled
        the draft cannot go live under the compiled state machine. The previously
        live revision stays approved: cases pin their revision.
        """
        from botocore.exceptions import ClientError

        pk = f"{KINDS[kind]}#{item_id}"
        now = now_iso()
        activated = {"at": now, "by": dict(approver), "checks": dict(checks or {})}
        rev_update: dict[str, Any] = {
            "Key": {"PK": pk, "SK": rev_sk(revision)},
            "UpdateExpression": (
                "SET #s = :approved, approver = :who, approvedAt = :now, "
                "activated = :activated"
                + (", approvedBindings = :bindings" if approved_bindings else "")
            ),
            "ConditionExpression": "#s = :draft AND updatedAt = :seen",
            "ExpressionAttributeNames": {"#s": "status"},
            "ExpressionAttributeValues": {
                ":approved": "approved",
                ":draft": "draft",
                ":who": dict(approver),
                ":now": now,
                ":seen": expected_updated_at,
                ":activated": json.dumps(
                    activated, separators=(",", ":"), ensure_ascii=False
                ),
                **({":bindings": dict(approved_bindings)} if approved_bindings else {}),
            },
        }
        meta_update: dict[str, Any] = {
            "Key": {"PK": pk, "SK": "META"},
            "UpdateExpression": "SET liveRevision = :rev, updatedAt = :now REMOVE draftRevision",
            "ConditionExpression": "draftRevision = :rev",
            "ExpressionAttributeValues": {":rev": revision, ":now": now},
        }
        conflict = (
            f"revision {revision} of {item_id!r} is no longer the draft that was read"
        )
        if triggers is not None:
            meta_update["UpdateExpression"] = (
                "SET liveRevision = :rev, updatedAt = :now, triggers = :trig "
                "REMOVE draftRevision"
            )
            meta_update["ExpressionAttributeValues"][":trig"] = dict(triggers)
            if previous_triggers:
                meta_update["ConditionExpression"] += (
                    " AND triggers.revision = :prevtrig"
                )
                meta_update["ExpressionAttributeValues"][":prevtrig"] = int(
                    previous_triggers["revision"]
                )
            else:
                meta_update["ConditionExpression"] += (
                    " AND attribute_not_exists(triggers)"
                )
            conflict += (
                ", its workflow's triggers changed, or another workflow claimed one of "
                "its trigger prefixes or queues"
            )
        self._transact(
            [{"Update": rev_update}, {"Update": meta_update}, *(trigger_entries or [])],
            ClientError,
            conflict,
        )
        return self.get_revision(kind, item_id, revision)

    def triggers_of(self, workflow_id: str) -> dict[str, Any]:
        """The live revision's trigger record (``triggers.TriggerPlan.record``), or {}."""
        meta = self._meta("workflow", workflow_id) or {}
        return dict(meta.get("triggers") or {})

    def retire(
        self,
        kind: str,
        item_id: str,
        revision: int,
        *,
        by: Mapping[str, str],
        trigger_entries: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Retire an approved revision: no new case starts on it. Cases already running
        on it continue. If it was live, the workflow or rule set has no live revision,
        and a workflow's trigger record is removed with ``trigger_entries`` (the claims
        it held) in the same transaction."""
        from botocore.exceptions import ClientError

        pk = f"{KINDS[kind]}#{item_id}"
        now = now_iso()
        meta = self._meta(kind, item_id) or {}
        entries: list[dict[str, Any]] = [
            {
                "Update": {
                    "Key": {"PK": pk, "SK": rev_sk(revision)},
                    "UpdateExpression": "SET #s = :retired, retiredBy = :who, retiredAt = :now",
                    "ConditionExpression": "#s = :approved",
                    "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": {
                        ":retired": "retired",
                        ":approved": "approved",
                        ":who": dict(by),
                        ":now": now,
                    },
                }
            }
        ]
        if int(meta.get("liveRevision") or 0) == revision:
            entries.append(
                {
                    "Update": {
                        "Key": {"PK": pk, "SK": "META"},
                        "UpdateExpression": "SET updatedAt = :now REMOVE liveRevision"
                        + (", triggers" if kind == "workflow" else ""),
                        "ConditionExpression": "liveRevision = :rev",
                        "ExpressionAttributeValues": {":rev": revision, ":now": now},
                    }
                }
            )
            entries.extend(trigger_entries or [])
        self._transact(
            entries,
            ClientError,
            f"revision {revision} of {item_id!r} is not approved, or changed concurrently",
        )
        return self.get_revision(kind, item_id, revision)

    def _transact(
        self, entries: list[dict[str, Any]], client_error: Any, conflict: str
    ) -> None:
        client = self.table.meta.client
        try:
            client.transact_write_items(
                TransactItems=[
                    {op: {**body, "TableName": self.table.name}}
                    for entry in entries
                    for op, body in entry.items()
                ]
            )
        except client_error as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "TransactionCanceledException"
            ):
                raise DefinitionConflict(conflict) from error
            raise

    @staticmethod
    def _revision_out(
        item: Mapping[str, Any], with_document: bool = True
    ) -> dict[str, Any]:
        document = (
            json.loads(item["document"])
            if with_document and item.get("document")
            else None
        )
        out = {
            "id": item["id"],
            "kind": item["kind"],
            "revision": int(item["revision"]),
            "status": item["status"],
            "source": item.get("source", ""),
            "author": item.get("author") or {},
            "approver": item.get("approver"),
            "approvedAt": item.get("approvedAt"),
            "updatedAt": item.get("updatedAt", ""),
            "parentRevision": int(item.get("parentRevision") or 0) or None,
            "stateMachineArn": item.get("stateMachineArn"),
            "approvedBindings": dict(item.get("approvedBindings") or {}),
            "compiled": json.loads(item["compiled"]) if item.get("compiled") else None,
            "activated": (
                json.loads(item["activated"]) if item.get("activated") else None
            ),
            "retiredAt": item.get("retiredAt"),
            "problems": list(item.get("problems") or []),
            "report": json.loads(item["report"]) if item.get("report") else {},
        }
        if document is not None:
            out["definition" if item["kind"] == "workflow" else "ruleSet"] = document
            if item["kind"] == "workflow":
                out["steps"] = flatten_steps(document)
        return out


def validate_document(kind: str, document: Mapping[str, Any]) -> list[str]:
    """Problems with a document, without storing it."""
    return [issue.message for issue in validate_document_issues(kind, document)]


def validate_document_issues(kind: str, document: Mapping[str, Any]) -> list[Issue]:
    """The problems with a document as issues (one each, in the same order), without
    storing it."""
    if kind not in KINDS:
        raise DefinitionError(f"unknown kind {kind!r}")
    _, issues = issues_of(kind, document)
    return issues


__all__ = [
    "DefinitionConflict",
    "DefinitionError",
    "DefinitionNotFound",
    "DefinitionStore",
    "WorkflowFormatError",
    "flatten_steps",
    "issues_of",
    "unreachable_steps",
    "validate_document",
    "validate_document_issues",
]
