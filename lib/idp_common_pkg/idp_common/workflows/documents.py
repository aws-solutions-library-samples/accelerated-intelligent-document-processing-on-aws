# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Documents a case runs through the host pipeline: the ``run_profile`` step (SPEC 6.1).

Two halves, one per function:

* ``DocumentSubmitter`` runs in the workflow step function. A compiled ``run_profile``
  task invokes it with a task token and waits. It copies the source object to
  ``InputBucket/workflows/<caseId>/<stepId>/<name>`` with the profile as
  ``config-version`` metadata (the host's supported submission path), and the case
  id, step id and the case's identifiers as document attributes. It stores the token
  under the case (``TOKEN#<stepId>``) and a ``DOCWAIT#<objectKey>`` item that maps the
  document back to the case, records ``document_submitted`` and returns. A source it
  must not read, a profile the stack does not have, or an object over the host's size
  limit is refused: the token is resolved at once with a refer, and an ``error`` event
  records why.
* ``DocumentSignal`` runs in ``DocumentSignalFunction``. It is invoked by the Object
  Created events of the run manifest (``<key>/runs/<run_id>/manifest.json``, written
  when a document's execution succeeds) and of the review status object
  (``<key>/review/status.json``), and every 15 minutes by a sweeper that reads every
  ``DOCWAIT`` item. Each time it reads the document's tracking row: a completed
  document with no review hold resolves the token with the document's facts, a
  failed, rejected or aborted one fails it with ``DocumentFailed``, a document held
  for review (``HITL_IN_PROGRESS``) keeps the step waiting, and an item past its
  deadline fails with ``DocumentTimedOut``.

The same function resumes ``human_task`` steps. A human task is a review item in the
host's review queues, and when a person submits or rejects it the queues write its
result to ``cases/<caseId>/<stepId>/review/result-<cycleId>.json`` in the OutputBucket;
that object's event resumes the step with ``resume_task``, which ``answerTask`` uses
too.

A calibration case's document is submitted the same way with ``submission-source:
test-studio`` (the host's Test Studio producer value), so the host never places it in a
review queue and applies no prefix or attribute mapping to it; its ``DOCWAIT`` item
names the run (``calibration``), and the signal does not wait for the legacy
pending-review mark the host's legacy review mode gives a Test Studio document with a
low-confidence section, because a calibration run measures the machine's output.

Resolving a token twice is harmless: the item is claimed with a conditional write
before anything is recorded, a ``document_result`` already recorded for the same
submission is not recorded again, and Step Functions' answer for a token it no longer
holds (``TaskTimedOut``, ``InvalidToken``, ``TaskDoesNotExist``) is logged at warning
and swallowed.

Nothing here logs a task token, an identifier value, an object key or a fact.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from ..review_queues.statuses import LegacyHitlStatus, ReviewStatus
from .cases import CaseStore, now_iso
from .compiler import DOCUMENT_FAILED, DOCUMENT_TIMED_OUT
from .ids import KEY_PREFIX
from .metrics import WorkflowMetrics, seconds_between
from .steps import (
    SYSTEM,
    StepRefusal,
    decimal_text,
    record_refusal,
    storable,
    wire,
)

logger = logging.getLogger(__name__)

DOCWAIT_PREFIX = "DOCWAIT#"
DOCWAIT_SK = "DOCWAIT"
TOKEN_PREFIX = "TOKEN#"  # nosec B105 - a sort-key prefix, not a credential
#: The host's own upload limit (the Jobs API's ``MAX_FILE_SIZE_BYTES`` default), which
#: is also the largest object one CopyObject call can copy.
MAX_SOURCE_BYTES = 5 * 1024**3
#: Step Functions refuses a task output over 256 KiB; facts or a record past this refer
#: instead.
MAX_OUTPUT_BYTES = 240 * 1024
#: A claim older than this is taken to belong to a signal that stopped part-way.
CLAIM_SECONDS = 300
#: How long a submitted document may have no tracking row before the sweeper fails it
#: (the host records a row within seconds of the upload; a document a preprocessing
#: hook replaced by a redacted copy has its row deleted).
UNTRACKED_SECONDS = 3600
#: A tracking row recorded this long before the submission belongs to an earlier
#: document at the same key (a second visit to the step), not to this one.
STALE_ROW_SKEW_SECONDS = 5

#: Tracking statuses (``ObjectStatus``) that end a document unsuccessfully.
FAILURE_STATUSES = frozenset(
    {
        "FAILED",
        "ABORTED",
        "REJECTED",
        "QUARANTINED",
        "MALWARE_SCAN_FAILED",
        "REDACTED_SUPERSEDED",
    }
)
SUCCESS_STATUS = "COMPLETED"
HOLD_STATUS = "HITL_IN_PROGRESS"
#: ``HITLStatus`` values meaning a review is still open: the review queues'
#: ``in_review`` and the legacy flow's pending spellings.
OPEN_REVIEW_STATUSES = frozenset(
    {
        ReviewStatus.IN_REVIEW,
        LegacyHitlStatus.PENDING_REVIEW,
        LegacyHitlStatus.REVIEW_PENDING,
        LegacyHitlStatus.IN_PROGRESS,
        LegacyHitlStatus.REVIEW_IN_PROGRESS,
    }
)
#: The ``submission-source`` a calibration document is submitted with: the host's Test
#: Studio producer (``idp_common.config.prefix_mappings.SUBMISSION_SOURCE_TEST_STUDIO``),
#: which review routing never holds in a queue.
CALIBRATION_SUBMISSION_SOURCE = "test-studio"
#: ``status`` values of the review status object.
#: ``document_result`` statuses the signal writes itself, for a document the host never
#: finished: no ``DocumentWaitSeconds`` is counted for them.
UNPRODUCED_STATUSES = frozenset({"TIMED_OUT", "NOT_TRACKED"})
REVIEW_SUCCESS = frozenset({ReviewStatus.COMPLETE, ReviewStatus.NOT_REVIEWED})
REVIEW_REJECTED = ReviewStatus.REJECTED

#: Step Functions' answers for a token that is already resolved or timed out.
_SPENT_TOKEN_CODES = frozenset({"TaskTimedOut", "InvalidToken", "TaskDoesNotExist"})
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def docwait_key(object_key: str) -> dict[str, str]:
    return {"PK": f"{DOCWAIT_PREFIX}{object_key}", "SK": DOCWAIT_SK}


def token_key(case_id: str, step_id: str) -> dict[str, str]:
    return {"PK": f"CASE#{case_id}", "SK": f"{TOKEN_PREFIX}{step_id}"}


def workflow_key(case_id: str, step_id: str, source_key: str) -> str:
    """``workflows/<caseId>/<stepId>/<name>``. The name is the source's last path
    segment with characters outside ``[A-Za-z0-9._-]`` replaced, so the key reads the
    same in an S3 event as in the tracking table; the extension is kept, since the
    host reads the file type from it."""
    name = _SAFE_NAME.sub("_", source_key.rsplit("/", 1)[-1])[:200]
    return f"{KEY_PREFIX}{case_id}/{step_id}/{name}"


def document_key_of(output_key: str) -> tuple[Optional[str], str]:
    """The submitted document's key, and which object announced it (``manifest`` or
    ``review``), from an OutputBucket key; ``(None, "")`` for any other key."""
    parts = output_key.split("/")
    if len(parts) < 6 or parts[0] != KEY_PREFIX.rstrip("/"):
        return None, ""
    key = "/".join(parts[:4])
    rest = parts[4:]
    if len(rest) == 3 and rest[0] == "runs" and rest[2] == "manifest.json":
        return key, "manifest"
    if rest == ["review", "status.json"]:
        return key, "review"
    return None, ""


def _epoch(text: Any) -> Optional[float]:
    if not isinstance(text, str) or not text:
        return None
    try:
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Task tokens
# ---------------------------------------------------------------------------


@dataclass
class TaskTokens:
    """Resolves task tokens. A token Step Functions no longer holds is not an error."""

    #: A boto3 ``stepfunctions`` client.
    client: Any

    def succeed(self, token: str, result: Mapping[str, Any]) -> bool:
        return self._send(
            "send_task_success", taskToken=token, output=json.dumps(wire(result))
        )

    def fail(self, token: str, error: str, cause: str) -> bool:
        return self._send(
            "send_task_failure", taskToken=token, error=error, cause=cause[:256]
        )

    def _send(self, method: str, **kwargs: Any) -> bool:
        from botocore.exceptions import ClientError

        try:
            getattr(self.client, method)(**kwargs)
            return True
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code", "")
            if code in _SPENT_TOKEN_CODES:
                logger.warning(
                    "workflow step: the task token was already spent (%s)", code
                )
                return False
            raise


def resume_task(
    cases: CaseStore,
    tokens: TaskTokens,
    metrics: WorkflowMetrics,
    task: Mapping[str, Any],
    token: str,
    output: Mapping[str, Any],
    *,
    actor: Mapping[str, str],
    questionnaire: Mapping[str, Any],
) -> bool:
    """Resume the step a human task waits on with its answer, and record it.

    ``task`` names the task (``caseId``, ``stepId``, ``taskId``, ``title``,
    ``taskType``, ``workflow``, ``createdAt``, ``expiresAt``); ``output`` is the step's
    ``$output``, and ``questionnaire`` the ``{id, version}`` it answered. The case is
    set ``running`` before ``SendTaskSuccess``, so the step that runs next may set it
    waiting again, and back to waiting when the call fails, which is raised. True once
    ``task_answered`` is recorded; False when the execution no longer waits for the
    token (the step timed out or the execution ended), which records ``task_expired``.
    """
    from .tasks import waiting_on_task

    case_id, step_id = str(task["caseId"]), str(task["stepId"])
    cases.set_status(case_id, "running", waitingOn=None)
    try:
        sent = tokens.succeed(token, {"status": "ok", "output": dict(output)})
    except Exception:
        cases.set_status(case_id, "waiting", waitingOn=waiting_on_task(task))
        raise
    # A calibration case answers from its script, so every task here is a production
    # (or test) case's.
    workflow = {"workflow": task.get("workflow") or {}}
    task_type = str(task.get("taskType") or "")
    title = str(task.get("title") or "")
    if not sent:
        metrics.case_metric(workflow, "TasksExpired", 1, TaskType=task_type)
        cases.append_event(
            case_id,
            "task_expired",
            actor=actor,
            step_id=step_id,
            title=title,
            output={
                "taskId": task["taskId"],
                "reason": "the step no longer waited for the answer",
            },
        )
        return False
    cases.append_event(
        case_id,
        "task_answered",
        actor=actor,
        step_id=step_id,
        title=title,
        output=storable(
            {
                "taskId": task["taskId"],
                "answers": output["answers"],
                "answeredBy": output["answeredBy"],
                "answeredAt": output["answeredAt"],
                "questionnaire": dict(questionnaire),
                "drafts": output["drafts"],
                **({"outcome": output["outcome"]} if "outcome" in output else {}),
            }
        ),
    )
    waited = seconds_between(task.get("createdAt"), output["answeredAt"])
    if waited is not None:
        metrics.case_metric(workflow, "TaskWaitSeconds", waited, TaskType=task_type)
    return True


# ---------------------------------------------------------------------------
# Submission (the step function)
# ---------------------------------------------------------------------------


@dataclass
class DocumentSubmitter:
    cases: CaseStore
    #: A boto3 ``s3`` client.
    s3: Any
    tokens: TaskTokens
    #: The stack's InputBucket: where documents are submitted.
    input_bucket: str
    #: Every bucket any case's source may be read from (the InputBucket and the
    #: OutputBucket).
    source_buckets: frozenset[str]
    #: Whether a configuration profile (version) of this name exists on the stack.
    profile_exists: Callable[[str], bool]
    #: The stack's TestSetBucket, a source for calibration cases only. Empty where the
    #: stack names none.
    test_set_bucket: str = ""
    clock: Callable[[], float] = field(default=time.time, repr=False)

    def submit(
        self,
        case: Mapping[str, Any],
        step_id: str,
        step: Mapping[str, Any],
        args: Any,
        output_schema: Optional[Mapping[str, Any]] = None,
        calibration: str = "",
    ) -> dict[str, Any]:
        """Submit the step's document, or refuse it. Returns what the state machine
        would route on; the task itself waits for its token either way.
        ``calibration`` is the run id of a calibration case."""
        args = dict(args) if isinstance(args, Mapping) else {}
        token = args.get("taskToken")
        if not isinstance(token, str) or not token:
            # Not refusable: there is no token to refuse with. The invoke fails, and
            # the task's Catch records the error.
            raise ValueError("a run_profile step was invoked without a task token")
        try:
            return self._submit(
                case, step_id, step, args, token, output_schema, calibration
            )
        except StepRefusal as refusal:
            result = refusal.result()
            self.cases.append_event(
                case["caseId"],
                "error",
                actor=SYSTEM,
                step_id=step_id,
                output={
                    "code": "DocumentRefused",
                    "message": refusal.reason[:500],
                    "stepType": "run_profile",
                },
            )
            self.tokens.succeed(token, result)
            logger.info("workflow step %s (run_profile): refused", step_id)
            return result

    # --- the source ---------------------------------------------------------------

    def _source(
        self, step_id: str, document: Any, calibration: str = ""
    ) -> tuple[str, str]:
        if document is None or (isinstance(document, str) and not document.strip()):
            raise StepRefusal(
                f"the document of {step_id} is missing",
                missing=[{"item": "document", "required_by": step_id}],
            )
        if not isinstance(document, str):
            raise StepRefusal(
                f"the document of {step_id} did not evaluate to an S3 URI or key"
            )
        text = document.strip()
        if text.startswith("s3://"):
            bucket, _, key = text[len("s3://") :].partition("/")
        elif "://" in text:
            raise StepRefusal(f"the document of {step_id} is not an s3:// URI")
        else:
            bucket, key = self.input_bucket, text.lstrip("/")
        calibration_source = (
            bool(calibration)
            and bool(self.test_set_bucket)
            and bucket == self.test_set_bucket
        )
        if bucket not in self.source_buckets and not calibration_source:
            raise StepRefusal(
                f"the document of {step_id} is in a bucket this case may not read; "
                "a document step reads only the stack's input and output buckets, "
                "and a calibration case also its test set bucket"
            )
        if not key or key.endswith("/"):
            raise StepRefusal(f"the document of {step_id} names no object")
        return bucket, key

    def _head(self, step_id: str, bucket: str, key: str) -> Mapping[str, Any]:
        from botocore.exceptions import ClientError

        try:
            head = self.s3.head_object(Bucket=bucket, Key=key)
        except ClientError as error:
            code = str(error.response.get("Error", {}).get("Code", ""))
            if code in ("404", "NoSuchKey", "NotFound"):
                raise StepRefusal(
                    f"the document of {step_id} does not exist",
                    missing=[{"item": "document", "required_by": step_id}],
                ) from error
            if code in ("403", "AccessDenied"):
                raise StepRefusal(
                    f"the document of {step_id} cannot be read by this stack"
                ) from error
            raise
        size = int(head.get("ContentLength") or 0)
        if size > MAX_SOURCE_BYTES:
            raise StepRefusal(
                f"the document of {step_id} is {size} bytes; the host accepts at most "
                f"{MAX_SOURCE_BYTES}"
            )
        if size == 0:
            raise StepRefusal(f"the document of {step_id} is empty")
        return head

    # --- submission -----------------------------------------------------------------

    def _metadata(
        self,
        case: Mapping[str, Any],
        step_id: str,
        step: Mapping[str, Any],
        calibration: str = "",
    ) -> tuple[dict[str, str], Optional[bytes]]:
        from idp_common.document_attributes import (
            AttributeValidationError,
            encode_for_upload,
            validate_attributes,
        )

        profile = str(step.get("profile") or "")
        base = {"config-version": profile}
        if calibration:
            # Never in a review queue, and never re-routed by a mapping.
            base["submission-source"] = CALIBRATION_SUBMISSION_SOURCE
        revision = step.get("revision")
        if revision:
            base["config-revision"] = str(int(revision))
        attributes = {
            **{str(k): str(v) for k, v in (case.get("identifiers") or {}).items()},
            "case_id": str(case["caseId"]),
            "step_id": step_id,
        }
        try:
            attributes = validate_attributes(attributes)
        except AttributeValidationError as error:
            raise StepRefusal(
                f"the case's identifiers cannot be document attributes ({error})"
            ) from error
        return encode_for_upload(attributes, base)

    def _submit(
        self,
        case: Mapping[str, Any],
        step_id: str,
        step: Mapping[str, Any],
        args: Mapping[str, Any],
        token: str,
        output_schema: Optional[Mapping[str, Any]],
        calibration: str = "",
    ) -> dict[str, Any]:
        from idp_common.document_attributes import (
            SIDECAR_URI_METADATA_KEY,
            sidecar_key_for,
        )

        case_id = str(case["caseId"])
        profile = str(step.get("profile") or "")
        if not profile or not self.profile_exists(profile):
            raise StepRefusal(
                f"{step_id} names profile {profile!r}, which is not a configuration "
                "profile of this stack"
            )
        bucket, key = self._source(step_id, args.get("document"), calibration)
        head = self._head(step_id, bucket, key)
        target = workflow_key(case_id, step_id, key)
        entered = str(args.get("enteredTime") or "")
        table = self.cases.table
        previous = table.get_item(Key=token_key(case_id, step_id)).get("Item") or {}
        retried = (
            previous.get("key") == target
            and previous.get("enteredTime") == entered
            and bool(entered)
            and bool(previous.get("submitted"))
        )
        now = self.clock()
        timeout = int(step.get("timeoutSeconds") or 86400)
        if retried:
            # A retried invoke of the same state: the document was already copied, so
            # only the token is new.
            from botocore.exceptions import ClientError

            for item_key in (token_key(case_id, step_id), docwait_key(target)):
                try:
                    # Never an upsert: an item already resolved stays resolved.
                    table.update_item(
                        Key=item_key,
                        UpdateExpression="SET #t = :t",
                        ConditionExpression="attribute_exists(PK)",
                        ExpressionAttributeNames={"#t": "token"},
                        ExpressionAttributeValues={":t": token},
                    )
                except ClientError as error:
                    if error.response.get("Error", {}).get("Code") != (
                        "ConditionalCheckFailedException"
                    ):
                        raise
            logger.info("workflow step %s (run_profile): token renewed", step_id)
            return {"status": "submitted", "output": {}}
        submitted_at = now_iso()
        expires_at = int(now) + timeout
        common = {
            "caseId": case_id,
            "stepId": step_id,
            "key": target,
            "token": token,
            "enteredTime": entered,
            "submittedAt": submitted_at,
            "expiresAt": expires_at,
            "profile": profile,
            # Whether a refer this document's result causes is one the definition
            # does not route (the DefaultRefer metric), as the step function judged it.
            "referDefault": bool(step.get("referDefault")),
        }
        waiting: dict[str, Any] = {**docwait_key(target), **common}
        if calibration:
            waiting["calibration"] = calibration
        if output_schema is not None:
            # As text: a JSON Schema may hold binary floats, which DynamoDB refuses.
            waiting["outputSchema"] = json.dumps(output_schema)
        table.put_item(Item=waiting)
        table.put_item(
            Item={**token_key(case_id, step_id), **common, "kind": "run_profile"}
        )
        metadata, sidecar = self._metadata(case, step_id, step, calibration)
        if sidecar is not None:
            sidecar_key = sidecar_key_for(target)
            self.s3.put_object(
                Bucket=self.input_bucket,
                Key=sidecar_key,
                Body=sidecar,
                ContentType="application/json",
            )
            metadata[SIDECAR_URI_METADATA_KEY] = (
                f"s3://{self.input_bucket}/{sidecar_key}"
            )
        copy_args: dict[str, Any] = {
            "Bucket": self.input_bucket,
            "Key": target,
            "CopySource": {"Bucket": bucket, "Key": key},
            # S3 metadata cannot be changed in place, so even a document already in
            # the InputBucket is copied under the workflow prefix with its own.
            "MetadataDirective": "REPLACE",
            "Metadata": metadata,
        }
        if head.get("ContentType"):
            copy_args["ContentType"] = head["ContentType"]
        self.s3.copy_object(**copy_args)
        table.update_item(
            Key=token_key(case_id, step_id),
            UpdateExpression="SET submitted = :y",
            ExpressionAttributeValues={":y": True},
        )
        self.cases.append_event(
            case_id,
            "document_submitted",
            actor=SYSTEM,
            step_id=step_id,
            title=str(step.get("title") or ""),
            output={
                "key": target,
                "class": "",
                "label": str(step.get("title") or ""),
                "source": f"s3://{bucket}/{key}",
                "profile": profile,
                "revision": int(step["revision"]) if step.get("revision") else None,
                "submission": submitted_at,
                "expiresAt": expires_at,
            },
        )
        _set_waiting(table, case_id, step_id, submitted_at, expires_at)
        logger.info("workflow step %s (run_profile): submitted", step_id)
        return {"status": "submitted", "output": {}}


def _set_waiting(
    table: Any, case_id: str, step_id: str, since: str, expires_at: int
) -> None:
    from botocore.exceptions import ClientError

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
                },
            },
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != (
            "ConditionalCheckFailedException"
        ):
            raise


# ---------------------------------------------------------------------------
# Facts
# ---------------------------------------------------------------------------


def _page_number(value: Any) -> Any:
    text = str(value)
    return int(text) if text.isdigit() else text


def _evidence(explainability: Any) -> tuple[dict[str, str], dict[str, list[Any]]]:
    """Per top-level field, the confidence and the pages the host recorded for it."""
    first = (
        explainability[0]
        if isinstance(explainability, list) and explainability
        else explainability
    )
    confidence: dict[str, str] = {}
    pages: dict[str, list[Any]] = {}
    if not isinstance(first, Mapping):
        return confidence, pages
    for name, entry in first.items():
        if not isinstance(entry, Mapping):
            continue
        value = entry.get("confidence")
        if isinstance(value, Decimal) and value.is_finite():
            confidence[str(name)] = decimal_text(value)
        found = sorted(
            {
                _page_number(g["page"])
                for g in entry.get("geometry") or []
                if isinstance(g, Mapping) and g.get("page") is not None
            },
            key=str,
        )
        if found:
            pages[str(name)] = found
    return confidence, pages


def document_facts(
    document: Any, read_json: Callable[[str], Any], *, output_bucket: str
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """``(class, facts, sections)`` of a processed document.

    ``facts`` maps each top-level extracted field to its value, across the document's
    sections in page order; a field two sections both extract keeps the first
    section's value. Every number is decimal text (the results are read with
    ``Decimal``, never as a binary float). ``sections`` records, per section in page
    order, its class, its pages, its own fields' values (``facts``), the fields it
    contributed, and the confidence and the pages the host recorded for each field.
    ``class`` is the first section's class.

    Only results under the document's own prefix of the output bucket are read.
    """
    facts: dict[str, Any] = {}
    sections: list[dict[str, Any]] = []
    prefix = f"s3://{output_bucket}/{document.input_key}/"

    def first_page(section: Any) -> int:
        numbers = [int(p) for p in section.page_ids if str(p).isdigit()]
        return min(numbers) if numbers else 0

    for section in sorted(document.sections, key=first_page):
        entry: dict[str, Any] = {
            "id": str(section.section_id),
            "class": str(section.classification or ""),
            "pages": [_page_number(p) for p in section.page_ids],
            "fields": [],
            "facts": {},
            "confidence": {},
            "fieldPages": {},
        }
        uri = section.extraction_result_uri or ""
        if uri.startswith(prefix):
            data = read_json(uri)
            result = data.get("inference_result") if isinstance(data, Mapping) else {}
            if isinstance(result, Mapping):
                for name, value in result.items():
                    entry["fields"].append(str(name))
                    entry["facts"][str(name)] = wire(value)
                    facts.setdefault(str(name), entry["facts"][str(name)])
            confidence, pages = _evidence(
                data.get("explainability_info") if isinstance(data, Mapping) else None
            )
            entry["confidence"], entry["fieldPages"] = confidence, pages
        elif uri:
            entry["unread"] = "the result is outside the document's output prefix"
        sections.append(entry)
    document_class = sections[0]["class"] if sections else ""
    return document_class, facts, sections


def result_sections(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``sections`` of a document step's result: each section's ``class``,
    ``pages`` and ``facts``, in the order given (``document_facts`` gives page order)."""
    return [
        {"class": s["class"], "pages": s["pages"], "facts": s["facts"]}
        for s in sections
    ]


def schema_problem(schema: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    """Empty when ``facts`` satisfy the step's output schema, else where they do not.
    The message names the path and the rule, never a value."""
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError

    try:
        validator = Draft202012Validator(dict(schema))
        validator.check_schema(dict(schema))
    except SchemaError as error:
        return f"the step's output schema is not a valid JSON Schema ({error.message[:200]})"
    errors = sorted(validator.iter_errors(dict(facts)), key=lambda e: list(e.path))
    if not errors:
        return ""
    first = errors[0]
    where = "/".join(str(p) for p in first.path) or "(the facts)"
    more = f" and {len(errors) - 1} more" if len(errors) > 1 else ""
    return f"at {where}: fails {first.validator}{more}"


# ---------------------------------------------------------------------------
# The signal (DocumentSignalFunction)
# ---------------------------------------------------------------------------


@dataclass
class DocumentSignal:
    cases: CaseStore
    tokens: TaskTokens
    #: The tracking row of a document key, as a ``Document`` (``ObjectStatus`` read as
    #: ``status``, ``HITLStatus`` as ``hitl_status``), or None when there is none:
    #: ``DocumentDynamoDBService.get_document`` with a consistent read.
    tracking: Callable[[str], Any]
    #: Reads an ``s3://`` URI as JSON with every number a ``Decimal``.
    read_json: Callable[[str], Any]
    output_bucket: str
    clock: Callable[[], float] = field(default=time.time, repr=False)
    #: A ``correlation.DocumentCorrelator``: documents outside ``workflows/`` go to
    #: it, and the sweeper hands it the waiters of ``wait_document`` steps. None
    #: where the stack does not correlate documents.
    waits: Any = None
    #: The workflow metrics (``DocumentWaitSeconds``, ``DefaultRefer``); disabled
    #: unless given.
    metrics: WorkflowMetrics = field(default_factory=WorkflowMetrics)

    # --- entry points -------------------------------------------------------------

    def on_object(self, bucket: str, key: str) -> str:
        """An Object Created event of the OutputBucket. Returns the outcome."""
        from ..review_queues.results import case_result_ids

        if bucket != self.output_bucket:
            return "ignored"
        ids = case_result_ids(key)
        if ids is not None:
            return self._review_result(key, *ids)
        document_key, which = document_key_of(key)
        if document_key is None:
            if self.waits is not None and not key.startswith(KEY_PREFIX):
                return self.waits.on_object(bucket, key)
            return "ignored"
        item = self.cases.table.get_item(
            Key=docwait_key(document_key), ConsistentRead=True
        ).get("Item")
        if not item:
            return "not-waiting"
        review = None
        if which == "review":
            review = self.read_json(f"s3://{self.output_bucket}/{key}")
        return self.resolve(item, review=review)

    def sweep(self) -> dict[str, int]:
        """Every waiting document, resolved from its tracking row; past its deadline,
        failed. Returns a count per outcome."""
        from boto3.dynamodb.conditions import Attr

        counts: dict[str, int] = {}
        documents = Attr("PK").begins_with(DOCWAIT_PREFIX) & Attr("SK").eq(DOCWAIT_SK)
        kwargs: dict[str, Any] = {"FilterExpression": documents}
        if self.waits is not None:
            # The wait_document waiters (WAIT#…) and their field registrations
            # (WAITFACTS), in the same scan.
            kwargs["FilterExpression"] = documents | Attr("PK").begins_with("WAIT")
        while True:
            page = self.cases.table.scan(**kwargs)
            for item in page.get("Items", []):
                try:
                    if not str(item.get("PK", "")).startswith(DOCWAIT_PREFIX):
                        outcome = self.waits.sweep_item(item)
                        counts[outcome] = counts.get(outcome, 0) + 1
                        continue
                    outcome = self.resolve(item, swept=True)
                except Exception:  # noqa: BLE001 - one item must not stop the sweep
                    logger.error(
                        "workflow document: sweeping step %s failed",
                        item.get("stepId"),
                        exc_info=True,
                    )
                    outcome = "error"
                counts[outcome] = counts.get(outcome, 0) + 1
            if "LastEvaluatedKey" not in page:
                return counts
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _review_result(
        self, key: str, case_id: str, step_id: str, cycle_id: str
    ) -> str:
        """A human task's review item ended (``review_queues``, "Case items"): its
        result resumes the step. The result must name the item and step its key names,
        and the task whose token waits: its correlation id is ``tasks.task_id`` of the
        token's seq. The token is taken first, so a result written twice, or one for a
        step that has moved on, resumes nothing."""
        from ..review_queues.models import from_dynamo
        from .tasks import TaskStore, task_id

        result = from_dynamo(self.read_json(f"s3://{self.output_bucket}/{key}"))
        subject = result.get("case") or {}
        seq = subject.get("seq")
        if (
            (subject.get("case_id"), subject.get("step_id")) != (case_id, step_id)
            or (result.get("item") or {}).get("cycle_id") != cycle_id
            or not isinstance(seq, int)
            or result.get("correlation_id") != task_id(case_id, step_id, seq)
        ):
            logger.warning("workflow review result: its body does not match its key")
            return "ignored"
        try:
            case = self.cases.get_case(case_id)
        except LookupError:
            return "not-waiting"
        if case.get("status") in ("closed", "failed"):
            return "not-waiting"
        tasks = TaskStore(self.cases.table)
        token = tasks.take_token(case_id, step_id, seq)
        if token is None:
            return "already-resolved"
        created = next((e for e in self.cases.events(case_id) if e["seq"] == seq), {})
        made = created.get("output") or {}
        user = str((result.get("submitted_by") or {}).get("user") or "")
        output = {
            "answers": result.get("answers") or {},
            # The review queues name the person by email.
            "answeredBy": {"kind": "user", "id": user, "email": user},
            "answeredAt": str(result.get("submitted_at") or ""),
            "questionnaireVersion": (result.get("questionnaire") or {}).get("version"),
            # The person's edits of the item's editable draft parts, by name.
            "drafts": result.get("drafts") or {},
        }
        if result.get("outcome") == "rejected":
            output["outcome"] = "rejected"
        task = {
            "caseId": case_id,
            "stepId": step_id,
            "taskId": result["correlation_id"],
            "title": created.get("title"),
            "taskType": made.get("taskType"),
            "workflow": case.get("workflow"),
            "createdAt": created.get("at"),
            "expiresAt": made.get("expiresAt"),
        }
        try:
            answered = resume_task(
                self.cases,
                self.tokens,
                self.metrics,
                task,
                token,
                output,
                actor={"kind": "user", "id": user},
                questionnaire=result.get("questionnaire") or {},
            )
        except Exception:
            tasks.put_token(case_id, step_id, seq, token)  # for the retried event
            raise
        outcome = "answered" if answered else "expired"
        logger.info("workflow review result for step %s: %s", step_id, outcome)
        return outcome

    # --- deciding -------------------------------------------------------------------

    def resolve(
        self,
        item: Mapping[str, Any],
        *,
        review: Any = None,
        swept: bool = False,
    ) -> str:
        now = self.clock()
        key = str(item["key"])
        document = self.tracking(key)
        submitted = _epoch(item.get("submittedAt"))
        if document is not None and submitted is not None:
            recorded = _epoch(getattr(document, "initial_event_time", None))
            if recorded is not None and recorded < submitted - STALE_ROW_SKEW_SECONDS:
                document = None  # an earlier document at the same key
        expired = now >= float(item.get("expiresAt") or 0)
        if document is None:
            if expired:
                return self._fail(item, "TIMED_OUT", DOCUMENT_TIMED_OUT)
            if swept and submitted is not None and now - submitted > UNTRACKED_SECONDS:
                return self._fail(item, "NOT_TRACKED", DOCUMENT_FAILED)
            return "waiting"
        status = getattr(document.status, "value", str(document.status))
        review_status = (
            str(review.get("status") or "") if isinstance(review, Mapping) else ""
        )
        if status in FAILURE_STATUSES or review_status == REVIEW_REJECTED:
            return self._fail(
                item, status if status in FAILURE_STATUSES else "REJECTED"
            )
        held = (
            status == HOLD_STATUS
            or (
                document.hitl_status in OPEN_REVIEW_STATUSES
                # A calibration document is a Test Studio one: a legacy pending-review
                # mark on it is annotation work, not a hold, and the run measures the
                # machine's output. A queue hold still holds.
                and not (
                    item.get("calibration")
                    and document.hitl_status != ReviewStatus.IN_REVIEW
                )
            )
            or review_status == ReviewStatus.IN_REVIEW
        )
        if status == SUCCESS_STATUS and not held:
            if review_status and review_status not in REVIEW_SUCCESS:
                return "waiting"
            return self._succeed(item, document)
        if expired:
            return self._fail(item, "TIMED_OUT", DOCUMENT_TIMED_OUT)
        return "held" if held else "waiting"

    # --- resolving ------------------------------------------------------------------

    def _claim(self, item: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        from botocore.exceptions import ClientError

        now = self.clock()
        try:
            claimed = self.cases.table.update_item(
                Key=docwait_key(str(item["key"])),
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
            if error.response.get("Error", {}).get("Code") == (
                "ConditionalCheckFailedException"
            ):
                return None  # resolved, or being resolved, by another signal
            raise
        return dict(claimed["Attributes"])

    def _recorded(self, case_id: str, step_id: str, submission: str) -> bool:
        return any(
            e["type"] == "document_result"
            and e.get("stepId") == step_id
            and (e.get("output") or {}).get("submission") == submission
            for e in self.cases.events(case_id)
        )

    def _record(
        self, item: Mapping[str, Any], output: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """Append ``document_result`` once per submission. Returns the case, or None
        when it has already ended, in which case nothing is recorded.

        A result the host produced (not a timeout, and not a document it never
        tracked) counts ``DocumentWaitSeconds``, from the submission to now, the first
        time it is recorded."""
        case_id, step_id = str(item["caseId"]), str(item["stepId"])
        try:
            case = self.cases.get_case(case_id)
        except LookupError:
            return None
        if case.get("status") in ("closed", "failed"):
            return None
        submission = str(item.get("submittedAt") or "")
        if self._recorded(case_id, step_id, submission):
            return case
        recorded = self.cases.append_event(
            case_id,
            "document_result",
            actor=SYSTEM,
            step_id=step_id,
            output=storable({**output, "key": item["key"], "submission": submission}),
        )
        if output.get("status") not in UNPRODUCED_STATUSES:
            waited = seconds_between(submission, recorded.get("at"))
            if waited is not None:
                self.metrics.case_metric(case, "DocumentWaitSeconds", waited)
        return case

    def _done(self, item: Mapping[str, Any]) -> None:
        """Remove the waiting items, and the case's waiting status when no other step
        of it still waits."""
        from boto3.dynamodb.conditions import Key
        from botocore.exceptions import ClientError

        table = self.cases.table
        case_id, step_id = str(item["caseId"]), str(item["stepId"])
        for key in (docwait_key(str(item["key"])), token_key(case_id, step_id)):
            try:
                table.delete_item(
                    Key=key,
                    ConditionExpression="#t = :t",
                    ExpressionAttributeNames={"#t": "token"},
                    ExpressionAttributeValues={":t": item["token"]},
                )
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != (
                    "ConditionalCheckFailedException"
                ):
                    raise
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
            if error.response.get("Error", {}).get("Code") != (
                "ConditionalCheckFailedException"
            ):
                raise

    def _fail(
        self, item: Mapping[str, Any], status: str, error: str = DOCUMENT_FAILED
    ) -> str:
        claimed = self._claim(item)
        if claimed is None:
            return "already-resolved"
        self._record(
            claimed,
            {"status": status, "class": "", "facts": {}, "sections": []},
        )
        self.tokens.fail(str(claimed["token"]), error, status)
        self._done(claimed)
        logger.info(
            "workflow document for step %s: %s", claimed.get("stepId"), status.lower()
        )
        return "failed" if error == DOCUMENT_FAILED else "timed-out"

    def _succeed(self, item: Mapping[str, Any], document: Any) -> str:
        claimed = self._claim(item)
        if claimed is None:
            return "already-resolved"
        step_id = str(claimed["stepId"])
        document_class, facts, sections = document_facts(
            document, self.read_json, output_bucket=self.output_bucket
        )
        status = SUCCESS_STATUS
        output = {
            "status": status,
            "class": document_class,
            "facts": facts,
            "sections": result_sections(sections),
            "documentKey": str(claimed["key"]),
        }
        reason = ""
        if len(json.dumps(output)) > MAX_OUTPUT_BYTES:
            reason = (
                f"the facts of {step_id} are larger than a step result can hold "
                f"({MAX_OUTPUT_BYTES} bytes)"
            )
            recorded_facts: dict[str, Any] = {}
            recorded_sections = [{**s, "facts": {}} for s in sections]
        else:
            recorded_facts, recorded_sections = facts, sections
            schema = claimed.get("outputSchema")
            if schema:
                problem = schema_problem(json.loads(str(schema)), facts)
                if problem:
                    reason = (
                        f"the facts of {step_id} do not match its output schema: "
                        f"{problem}"
                    )
        case = self._record(
            claimed,
            {
                "status": status,
                "class": document_class,
                "facts": recorded_facts,
                "sections": recorded_sections,
                **({"reason": reason} if reason else {}),
            },
        )
        if reason:
            if case is not None:
                record_refusal(
                    self.cases,
                    self.metrics,
                    case,
                    step_id,
                    "run_profile",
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
        logger.info(
            "workflow document for step %s: %s",
            step_id,
            "completed" if not reason else "completed, referred",
        )
        return "completed" if not reason else "referred"


class ObjectTooLarge(ValueError):
    """An object over the size a reader was given. Its body was not read."""


def read_s3_json(
    s3_client: Any, bucket: str, key: str, *, max_bytes: Optional[int] = None
) -> tuple[Any, str]:
    """An object as JSON with every number a ``Decimal`` (never a float), and its
    version id ("" where the bucket keeps none). An object over ``max_bytes`` raises
    ``ObjectTooLarge`` before its body is read."""
    response = s3_client.get_object(Bucket=bucket, Key=key)
    if max_bytes is not None and int(response.get("ContentLength") or 0) > max_bytes:
        response["Body"].close()
        raise ObjectTooLarge(f"the object is larger than {max_bytes} bytes")
    body = response["Body"].read()
    value = json.loads(body, parse_float=Decimal, parse_int=Decimal)
    return value, str(response.get("VersionId") or "")


def s3_json_reader(s3_client: Any) -> Callable[[str], Any]:
    """Reads an ``s3://`` URI as JSON with every number a ``Decimal`` (never a float)."""
    from idp_common.utils import parse_s3_uri

    def read(uri: str) -> Any:
        bucket, key = parse_s3_uri(uri)
        return read_s3_json(s3_client, bucket, key)[0]

    return read
