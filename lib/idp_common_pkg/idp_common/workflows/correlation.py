# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Documents a case waits for: the ``wait_document`` step (SPEC 6.3, D-18).

A ``wait_document`` step waits for a document the case did not submit: one that
arrives on its own, through any ordinary upload to the host, and carries the case's
identifier. Two halves, one per function:

* ``WaitRegistrar`` runs in the workflow step function. A compiled ``wait_document``
  task invokes it with a task token and waits. It reads the case's identifier named by
  the step's ``correlateBy`` (a case without one refers at once, and so does a step
  whose ``profile`` the stack does not have), stores a **waiter**,
  ``WAIT#<correlateBy>#<value>`` / ``CASE#<caseId>#<stepId>``, and the task token under
  the case (``TOKEN#<stepId>``, as a run_profile step does), records ``wait_started``,
  sets the case ``waiting`` and returns. When the step can match on an extracted field,
  it also records ``<correlateBy>#<matchFact>`` under ``WAITFACTS``, so the correlator
  knows which fields to read.
* ``DocumentCorrelator`` runs in ``DocumentSignalFunction``. It is invoked by the same
  Object Created events of the OutputBucket as the run_profile signal (a run manifest,
  a review status object), for documents that are **not** under ``workflows/``. Once the
  document's tracking row says it completed with no open review, it looks for waiters:

  1. **identifier**: each document attribute (``idp-attr-claim-number`` reaches the
     tracking row as ``claim_number``) names ``WAIT#<name>#<value>``;
  2. **extracted**: when no attribute matched, each registered ``matchFact`` is read
     from the document's extracted facts, for a ``correlateBy`` the document does not
     carry as an attribute (an attribute that names another value is never overruled
     by an extracted one).

  A waiter counts while it is before its deadline, when its ``profile`` (if any) is the
  one the host processed the document under (``ConfigVersion`` on the tracking row),
  and when its ``documentClass`` (if any) is the document's class. The profile comes
  first, because the class and the facts are that profile's reading. Exactly one
  waiter that counts is resolved: ``wait_resolved`` and ``document_result`` are
  recorded, and the token succeeds with ``{status, class, facts, sections,
  documentKey}``, the shape a run_profile step's result has. No waiter: nothing
  happens; when a waiter was passed over only for its profile, the log says so and the
  wait goes on, so a reprocess under the step's profile can still resolve it. Two or
  more: nothing is attached to any case; the ``WorkflowCorrelationAmbiguous`` metric
  counts it and the log records how many matched. A triage task for that document is
  a later slice.

The 15-minute sweeper fails a waiter past its deadline with ``DocumentTimedOut`` and
deletes a waiter whose case has ended or whose token is no longer the step's.

Resolving is idempotent as the run_profile signal is: the waiter is claimed with a
conditional write before anything is recorded, an event already recorded for the same
wait is not recorded again, and a spent token is logged at warning and swallowed.

Nothing here logs a task token, an identifier value, an object key or a fact.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .cases import MAX_IDENTIFIER_CHARS, CaseStore, now_iso
from .compiler import DOCUMENT_TIMED_OUT
from .documents import (
    CLAIM_SECONDS,
    FAILURE_STATUSES,
    HOLD_STATUS,
    KEY_PREFIX,
    MAX_OUTPUT_BYTES,
    OPEN_REVIEW_STATUSES,
    REVIEW_SUCCESS,
    SUCCESS_STATUS,
    TOKEN_PREFIX,
    TaskTokens,
    document_facts,
    result_sections,
    token_key,
)
from .metrics import WorkflowMetrics
from .steps import SYSTEM, StepRefusal, record_refusal, storable

logger = logging.getLogger(__name__)

WAIT_PREFIX = "WAIT#"
#: The partition holding which extracted fields the live waiters match on.
WAITFACTS_PK = "WAITFACTS"
#: The prefix every item the correlator owns starts with (``WAIT#…`` and
#: ``WAITFACTS``), for the sweeper's scan.
SWEEP_PREFIX = "WAIT"
#: The metric counting documents that matched more than one waiting step.
AMBIGUOUS_METRIC = "WorkflowCorrelationAmbiguous"
#: An identifier name, as the case store keeps it and an attribute key decodes to.
IDENTIFIER_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_MANIFEST = re.compile(r"^(?P<key>.+)/runs/[^/]+/manifest\.json$")
_REVIEW_SUFFIX = "/review/status.json"


def wait_pk(correlate_by: str, value: str) -> str:
    return f"{WAIT_PREFIX}{correlate_by}#{value}"


def waiter_key(
    correlate_by: str, value: str, case_id: str, step_id: str
) -> dict[str, str]:
    return {"PK": wait_pk(correlate_by, value), "SK": f"CASE#{case_id}#{step_id}"}


def fact_key(correlate_by: str, match_fact: str) -> dict[str, str]:
    return {"PK": WAITFACTS_PK, "SK": f"{correlate_by}#{match_fact}"}


def identifier_value(value: Any) -> Optional[str]:
    """A value as a case identifier holds it (``cases.normalize_identifiers``): text
    or an integer, trimmed, 1 to 256 characters, no ``#``. None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        return None
    text = str(value).strip()
    if not text or len(text) > MAX_IDENTIFIER_CHARS or "#" in text:
        return None
    return text


def arrival_key_of(output_key: str) -> tuple[Optional[str], str]:
    """The document key an OutputBucket run manifest or review status object belongs
    to, and which it is (``manifest`` or ``review``); ``(None, "")`` for any other key
    and for a workflow submission (``workflows/…``), which the run_profile signal owns."""
    document_key, which = None, ""
    if output_key.endswith(_REVIEW_SUFFIX):
        document_key, which = output_key[: -len(_REVIEW_SUFFIX)], "review"
    else:
        match = _MANIFEST.match(output_key)
        if match:
            document_key, which = match.group("key"), "manifest"
    if not document_key or document_key.startswith(KEY_PREFIX):
        return None, ""
    return document_key, which


def _conditional_failed(error: Any) -> bool:
    return error.response.get("Error", {}).get("Code") == (
        "ConditionalCheckFailedException"
    )


def _release_case(table: Any, case_id: str) -> None:
    """Return a waiting case to ``running`` when no step of it waits any more."""
    from boto3.dynamodb.conditions import Key
    from botocore.exceptions import ClientError

    others = table.query(
        KeyConditionExpression=Key("PK").eq(f"CASE#{case_id}")
        & Key("SK").begins_with(TOKEN_PREFIX),
        ConsistentRead=True,
        Limit=1,
    ).get("Items")
    if others:
        return
    try:
        table.update_item(
            Key={"PK": f"CASE#{case_id}", "SK": "META"},
            UpdateExpression="SET #s = :r REMOVE waitingOn",
            ConditionExpression="#s = :w",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":r": "running", ":w": "waiting"},
        )
    except ClientError as error:
        if not _conditional_failed(error):
            raise


def _delete_if_token(table: Any, key: Mapping[str, str], token: str) -> None:
    from botocore.exceptions import ClientError

    try:
        table.delete_item(
            Key=dict(key),
            ConditionExpression="#t = :t",
            ExpressionAttributeNames={"#t": "token"},
            ExpressionAttributeValues={":t": token},
        )
    except ClientError as error:
        if not _conditional_failed(error):
            raise


# ---------------------------------------------------------------------------
# Registration (the step function)
# ---------------------------------------------------------------------------


@dataclass
class WaitRegistrar:
    cases: CaseStore
    tokens: TaskTokens
    #: Whether a configuration profile of this name exists on the stack. None where
    #: the step function reads no configuration table: a step's profile is then not
    #: checked when it registers.
    profile_exists: Optional[Callable[[str], bool]] = None
    clock: Callable[[], float] = field(default=time.time, repr=False)

    def register(
        self,
        case: Mapping[str, Any],
        step_id: str,
        step: Mapping[str, Any],
        args: Any,
    ) -> dict[str, Any]:
        """Register the step's waiter, or refuse it. The task waits for its token
        either way: a refusal resolves the token at once with a refer."""
        args = dict(args) if isinstance(args, Mapping) else {}
        token = args.get("taskToken")
        if not isinstance(token, str) or not token:
            raise ValueError("a wait_document step was invoked without a task token")
        try:
            return self._register(case, step_id, step, args, token)
        except StepRefusal as refusal:
            result = refusal.result()
            self.cases.append_event(
                str(case["caseId"]),
                "error",
                actor=SYSTEM,
                step_id=step_id,
                output={
                    "code": "WaitRefused",
                    "message": refusal.reason[:500],
                    "stepType": "wait_document",
                },
            )
            self.tokens.succeed(token, result)
            logger.info("workflow step %s (wait_document): refused", step_id)
            return result

    def _register(
        self,
        case: Mapping[str, Any],
        step_id: str,
        step: Mapping[str, Any],
        args: Mapping[str, Any],
        token: str,
    ) -> dict[str, Any]:
        from botocore.exceptions import ClientError

        case_id = str(case["caseId"])
        correlate_by = str(step.get("correlateBy") or "").strip().lower()
        if not IDENTIFIER_NAME.match(correlate_by):
            raise StepRefusal(
                f"{step_id} correlates by {correlate_by!r}, which is not an identifier name"
            )
        value = identifier_value((case.get("identifiers") or {}).get(correlate_by))
        if value is None:
            raise StepRefusal(
                f"the case has no {correlate_by} identifier, which {step_id} waits on"
            )
        profile = str(step.get("profile") or "")
        if (
            profile
            and self.profile_exists is not None
            and not self.profile_exists(profile)
        ):
            raise StepRefusal(
                f"{step_id} names profile {profile!r}, which is not a configuration "
                "profile of this stack"
            )
        match_fact = str(step.get("matchFact") or "") or correlate_by
        document_class = str(step.get("documentClass") or "")
        entered = str(args.get("enteredTime") or "")
        table = self.cases.table
        key = waiter_key(correlate_by, value, case_id, step_id)
        previous = table.get_item(Key=token_key(case_id, step_id)).get("Item") or {}
        if (
            previous.get("kind") == "wait_document"
            and previous.get("waitPk") == key["PK"]
            and previous.get("enteredTime") == entered
            and bool(entered)
        ):
            # A retried invoke of the same state: only the token is new.
            for item_key in (token_key(case_id, step_id), key):
                try:
                    table.update_item(
                        Key=item_key,
                        UpdateExpression="SET #t = :t",
                        ConditionExpression="attribute_exists(PK)",
                        ExpressionAttributeNames={"#t": "token"},
                        ExpressionAttributeValues={":t": token},
                    )
                except ClientError as error:
                    if not _conditional_failed(error):
                        raise
            logger.info("workflow step %s (wait_document): token renewed", step_id)
            return {"status": "waiting", "output": {}}
        now = self.clock()
        since = now_iso()
        expires_at = int(now) + int(step.get("timeoutSeconds") or 1209600)
        common = {
            "caseId": case_id,
            "stepId": step_id,
            "token": token,
            "enteredTime": entered,
            "since": since,
            "expiresAt": expires_at,
            "correlateBy": correlate_by,
            "matchFact": match_fact,
            "documentClass": document_class,
            # Empty: a document processed under any profile counts.
            "profile": profile,
            "title": str(step.get("title") or ""),
            # As a run_profile step's (documents): for the DefaultRefer metric.
            "referDefault": bool(step.get("referDefault")),
        }
        table.put_item(Item={**key, **common})
        table.put_item(
            Item={
                **token_key(case_id, step_id),
                **common,
                "kind": "wait_document",
                "waitPk": key["PK"],
                "waitSk": key["SK"],
            }
        )
        try:
            # Which extracted field to read for this identifier, for as long as any
            # waiter needs it (the table's time to live removes it after that).
            table.update_item(
                Key=fact_key(correlate_by, match_fact),
                UpdateExpression="SET correlateBy = :c, matchFact = :m, expiresAt = :e",
                ConditionExpression="attribute_not_exists(expiresAt) OR expiresAt < :e",
                ExpressionAttributeValues={
                    ":c": correlate_by,
                    ":m": match_fact,
                    ":e": expires_at,
                },
            )
        except ClientError as error:
            if not _conditional_failed(error):
                raise
        self.cases.append_event(
            case_id,
            "wait_started",
            actor=SYSTEM,
            step_id=step_id,
            title=str(step.get("title") or ""),
            output={
                "waitingFor": correlate_by,
                "correlateBy": correlate_by,
                "matchFact": match_fact,
                "documentClass": document_class,
                "profile": profile,
                "since": since,
                "expiresAt": expires_at,
            },
        )
        try:
            table.update_item(
                Key={"PK": f"CASE#{case_id}", "SK": "META"},
                UpdateExpression="SET #s = :w, waitingOn = :on",
                ConditionExpression="#s IN (:r, :w)",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":w": "waiting",
                    ":r": "running",
                    ":on": {
                        "kind": "document",
                        "stepId": step_id,
                        "since": since,
                        "expiresAt": expires_at,
                        "waitingFor": correlate_by,
                        # Definition-level names a UI can show ("Waiting for Vet
                        # Notes", and the profile to send it under); never an
                        # identifier value.
                        "documentClass": document_class or "",
                        "profile": profile,
                        "title": str(step.get("title") or ""),
                    },
                },
            )
        except ClientError as error:
            if not _conditional_failed(error):
                raise
        logger.info("workflow step %s (wait_document): waiting", step_id)
        return {"status": "waiting", "output": {}}

    def cancel(self, case_id: str, step_id: str) -> bool:
        """Remove a step's waiter after its task ended another way (Step Functions'
        own timeout, or an error), so no document resolves it later. True when there
        was one."""
        table = self.cases.table
        item = (
            table.get_item(Key=token_key(case_id, step_id), ConsistentRead=True).get(
                "Item"
            )
            or {}
        )
        if item.get("kind") != "wait_document":
            return False
        token = str(item.get("token") or "")
        _delete_if_token(
            table, {"PK": str(item["waitPk"]), "SK": str(item["waitSk"])}, token
        )
        _delete_if_token(table, token_key(case_id, step_id), token)
        _release_case(table, case_id)
        return True


# ---------------------------------------------------------------------------
# Correlation (DocumentSignalFunction)
# ---------------------------------------------------------------------------


@dataclass
class DocumentCorrelator:
    cases: CaseStore
    tokens: TaskTokens
    #: The tracking row of a document key, as a ``Document``, or None: the host's
    #: ``DocumentDynamoDBService.get_document`` with a consistent read. Its
    #: ``attributes`` are the row's ``DocumentAttributes``.
    tracking: Callable[[str], Any]
    #: Reads an ``s3://`` URI as JSON with every number a ``Decimal``.
    read_json: Callable[[str], Any]
    output_bucket: str
    #: The workflow metrics (``WorkflowCorrelationAmbiguous``, ``DefaultRefer``);
    #: disabled unless given.
    metrics: WorkflowMetrics = field(default_factory=WorkflowMetrics, repr=False)
    clock: Callable[[], float] = field(default=time.time, repr=False)

    # --- entry points -------------------------------------------------------------

    def on_object(self, bucket: str, key: str) -> str:
        """An Object Created event of the OutputBucket outside ``workflows/``."""
        if bucket != self.output_bucket:
            return "ignored"
        document_key, which = arrival_key_of(key)
        if document_key is None:
            return "ignored"
        document = self.tracking(document_key)
        if document is None:
            return "not-tracked"
        review = None
        if which == "review":
            review = self.read_json(f"s3://{self.output_bucket}/{key}")
        if not _final(document, review):
            return "not-final"
        return self.correlate(document_key, document)

    def sweep_item(self, item: Mapping[str, Any]) -> str:
        """One correlator item the sweeper found: an expired waiter fails, a waiter
        whose case ended or whose token was superseded is deleted, and an expired
        extracted-field registration is deleted."""
        table = self.cases.table
        now = self.clock()
        expired = now >= float(item.get("expiresAt") or 0)
        if item.get("PK") == WAITFACTS_PK:
            if not expired:
                return "registered"
            table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            return "registration-expired"
        if expired:
            claimed = self._claim(item)
            if claimed is None:
                return "already-resolved"
            self.tokens.fail(str(claimed["token"]), DOCUMENT_TIMED_OUT, "TIMED_OUT")
            self._done(claimed)
            logger.info("workflow wait for step %s: timed out", claimed.get("stepId"))
            return "timed-out"
        case_id, step_id = str(item.get("caseId")), str(item.get("stepId"))
        holder = (
            table.get_item(Key=token_key(case_id, step_id), ConsistentRead=True).get(
                "Item"
            )
            or {}
        )
        try:
            ended = self.cases.get_case(case_id).get("status") in ("closed", "failed")
        except LookupError:
            ended = True
        if ended or holder.get("token") != item.get("token"):
            _delete_if_token(
                table, {"PK": item["PK"], "SK": item["SK"]}, str(item["token"])
            )
            return "stale"
        return "waiting"

    # --- matching -------------------------------------------------------------------

    def correlate(self, document_key: str, document: Any) -> str:
        """Attach a completed document to the one step waiting for it, if exactly one
        is. Returns the outcome."""
        cached: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = []

        def facts() -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
            if not cached:
                cached.append(
                    document_facts(
                        document, self.read_json, output_bucket=self.output_bucket
                    )
                )
            return cached[0]

        attributes = getattr(document, "attributes", None) or {}
        # The profile the host processed the document under, as its intake resolved it.
        profile = str(getattr(document, "config_version", None) or "")
        # The waiters passed over only because they read another profile's documents.
        other_profile: set[tuple[str, str]] = set()
        carried: set[str] = set()
        found: list[dict[str, Any]] = []
        for name in sorted(attributes):
            value = identifier_value(attributes[name])
            if value is None or not IDENTIFIER_NAME.match(str(name)):
                continue
            carried.add(str(name))
            found += self._waiters(str(name), value)
        method = "identifier"
        candidates = self._live(found, facts, profile, other_profile)
        if not candidates:
            method = "extracted"
            found = []
            for registration in self._registrations():
                correlate_by = str(registration.get("correlateBy") or "")
                match_fact = str(registration.get("matchFact") or "")
                if not correlate_by or correlate_by in carried:
                    continue
                value = identifier_value(facts()[1].get(match_fact))
                if value is None:
                    continue
                found += [
                    w
                    for w in self._waiters(correlate_by, value)
                    if (w.get("matchFact") or correlate_by) == match_fact
                ]
            candidates = self._live(found, facts, profile, other_profile)
        if not candidates:
            if other_profile:
                logger.info(
                    "workflow correlation: %d waiting step(s) match this document but "
                    "read documents processed under another profile; it was attached "
                    "to none, and they go on waiting",
                    len(other_profile),
                )
                return "other-profile"
            logger.info("workflow correlation: no step waits for this document")
            return "unmatched"
        if len(candidates) > 1:
            self.metrics.emit(AMBIGUOUS_METRIC, 1)
            logger.warning(
                "workflow correlation: %d waiting steps match one document; it was "
                "attached to none",
                len(candidates),
            )
            return "ambiguous"
        return self._resolve(candidates[0], method, document_key, facts())

    def _waiters(self, correlate_by: str, value: str) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(wait_pk(correlate_by, value)),
            "ConsistentRead": True,
        }
        while True:
            page = self.cases.table.query(**kwargs)
            out.extend(dict(item) for item in page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _registrations(self) -> list[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        now = self.clock()
        out: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(WAITFACTS_PK),
        }
        while True:
            page = self.cases.table.query(**kwargs)
            out.extend(
                dict(item)
                for item in page.get("Items", [])
                if float(item.get("expiresAt") or 0) > now
            )
            if "LastEvaluatedKey" not in page:
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _live(
        self,
        found: list[dict[str, Any]],
        facts: Callable[[], tuple[str, Any, Any]],
        profile: str,
        other_profile: set[tuple[str, str]],
    ) -> list[dict[str, Any]]:
        """The waiters that can take this document: not past their deadline, reading
        the profile it was processed under when they name one, and of its class when
        they name one. One per waiter key. A waiter passed over for its profile alone
        is added to ``other_profile``.

        The profile is compared before the class: the class and the facts are what
        that profile read, and mean nothing to a step that reads another."""
        now = self.clock()
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for waiter in found:
            key = (str(waiter["PK"]), str(waiter["SK"]))
            if now >= float(waiter.get("expiresAt") or 0):
                continue
            reads = str(waiter.get("profile") or "")
            if reads and reads != profile:
                other_profile.add(key)
                continue
            wanted = str(waiter.get("documentClass") or "")
            if wanted and wanted.casefold() != str(facts()[0]).casefold():
                continue
            out[key] = waiter
        return list(out.values())

    # --- resolving ------------------------------------------------------------------

    def _claim(self, item: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        from botocore.exceptions import ClientError

        now = self.clock()
        try:
            claimed = self.cases.table.update_item(
                Key={"PK": item["PK"], "SK": item["SK"]},
                UpdateExpression="SET claimedAt = :now",
                ConditionExpression=(
                    "#t = :t AND (attribute_not_exists(claimedAt) OR claimedAt < :stale)"
                ),
                ExpressionAttributeNames={"#t": "token"},
                ExpressionAttributeValues={
                    ":now": Decimal(int(now)),
                    ":stale": Decimal(int(now) - CLAIM_SECONDS),
                    ":t": item["token"],
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as error:
            if _conditional_failed(error):
                return None  # resolved, or being resolved, by another signal
            raise
        return dict(claimed["Attributes"])

    def _recorded(self, case_id: str, step_id: str, kind: str, since: str) -> bool:
        return any(
            e["type"] == kind
            and e.get("stepId") == step_id
            and (e.get("output") or {}).get("submission") == since
            for e in self.cases.events(case_id)
        )

    def _done(self, waiter: Mapping[str, Any]) -> None:
        table = self.cases.table
        token = str(waiter["token"])
        case_id, step_id = str(waiter["caseId"]), str(waiter["stepId"])
        _delete_if_token(table, {"PK": waiter["PK"], "SK": waiter["SK"]}, token)
        _delete_if_token(table, token_key(case_id, step_id), token)
        _release_case(table, case_id)

    def _resolve(
        self,
        waiter: Mapping[str, Any],
        method: str,
        document_key: str,
        facts: tuple[str, dict[str, Any], list[dict[str, Any]]],
    ) -> str:
        claimed = self._claim(waiter)
        if claimed is None:
            return "already-resolved"
        case_id, step_id = str(claimed["caseId"]), str(claimed["stepId"])
        try:
            case: Optional[dict[str, Any]] = self.cases.get_case(case_id)
        except LookupError:
            case = None
        if case is None or case.get("status") in ("closed", "failed"):
            self._done(claimed)
            return "case-ended"
        document_class, values, sections = facts
        output = {
            "status": SUCCESS_STATUS,
            "class": document_class,
            "facts": values,
            "sections": result_sections(sections),
            "documentKey": document_key,
        }
        reason = ""
        if len(json.dumps(output)) > MAX_OUTPUT_BYTES:
            reason = (
                f"the facts of {step_id} are larger than a step result can hold "
                f"({MAX_OUTPUT_BYTES} bytes)"
            )
        since = str(claimed.get("since") or "")
        if not self._recorded(case_id, step_id, "wait_resolved", since):
            self.cases.append_event(
                case_id,
                "wait_resolved",
                actor=SYSTEM,
                step_id=step_id,
                title=str(claimed.get("title") or ""),
                output={
                    "method": method,
                    "documentKey": document_key,
                    "correlateBy": str(claimed.get("correlateBy") or ""),
                    "submission": since,
                },
            )
        if not self._recorded(case_id, step_id, "document_result", since):
            self.cases.append_event(
                case_id,
                "document_result",
                actor=SYSTEM,
                step_id=step_id,
                output=storable(
                    {
                        "status": SUCCESS_STATUS,
                        "class": document_class,
                        "facts": {} if reason else values,
                        "sections": (
                            [{**s, "facts": {}} for s in sections]
                            if reason
                            else sections
                        ),
                        "key": document_key,
                        "label": str(claimed.get("title") or ""),
                        "submission": since,
                        "method": method,
                        **({"reason": reason} if reason else {}),
                    }
                ),
            )
        if reason:
            record_refusal(
                self.cases,
                self.metrics,
                case,
                step_id,
                "wait_document",
                str(claimed.get("title") or ""),
                reason,
            )
            if claimed.get("referDefault"):
                self.metrics.case_metric(case, "DefaultRefer", 1)
            result: dict[str, Any] = {"status": "refer", "output": {}, "reason": reason}
        else:
            result = {"status": "ok", "output": output}
        self.tokens.succeed(str(claimed["token"]), result)
        self._done(claimed)
        logger.info("workflow wait for step %s: resolved (%s)", step_id, method)
        return "resolved" if not reason else "referred"


def _final(document: Any, review: Any) -> bool:
    """Whether a document is completed with no open review: the only state in which
    it can satisfy a wait. A failed document satisfies none; the wait goes on."""
    status = getattr(document.status, "value", str(document.status))
    review_status = (
        str(review.get("status") or "") if isinstance(review, Mapping) else ""
    )
    if status in FAILURE_STATUSES or status != SUCCESS_STATUS:
        return False
    if status == HOLD_STATUS or document.hitl_status in OPEN_REVIEW_STATUSES:
        return False
    return not review_status or review_status in REVIEW_SUCCESS
