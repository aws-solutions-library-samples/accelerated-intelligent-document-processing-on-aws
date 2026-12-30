# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The run a routing rule's ``run_from`` action asks for.

The Review Routing step answers ``rerun`` when the outcome that applies is a
``run_from`` action: run the document again from a step, under another
configuration profile, with settings overridden (``config.run_overrides``), or
both. The state machine ends the run there, the way a review hold ends it, and
puts what the tracker needs to queue the next run in the execution output under
``rerun`` (:class:`RerunRequest`): the step, the profile, the overrides, the run
kind, the resubmit token and where the routing record is. The overrides are
model ids and numbers, which are not personal data; logs name their keys only.
The workflow tracker reads it when the run has ended and queues the run that
follows (:class:`RoutingRerunSender`), after its own write of the tracking row,
so nothing the old run writes can overwrite the queued document.

The routing record (``review_queues.models.RoutedBy``) holds the values the
routing rule read, which can be extracted values. It never travels through the
execution: the routing step stores it on the document's tracking row
(:func:`store_record`, the attribute ``RoutingRerun``), where the document's own
access rules apply, and the sender moves it into the history entry of the run
left behind and removes it from the row.

The run that follows has the kind ``routing_rerun``. It keeps the document's id,
input key and tracking row, the output of the steps before its start (OCR
always) and the document's metering, which the queue processor carries into the
run's baseline. Without a profile it keeps the profile and revision it was
pinned to. Its plan carries the overrides, which the queue processor puts on the
document for that run only, and the tracking row records them
(``ConfigOverrides``). The run left behind gets the document history entry
``rerun_by_routing``, with the overrides.

Both halves ask :func:`rerun_check` whether the document can run again there:
the routing step before it ends the run, and the sender before it queues the
next one, since the profile can change in between.

The hand-off is keyed on the request's resubmit token. The routing record on the
row carries it, so an event of the old run that is delivered again finds no
record of its own once the run that follows was queued, and writes nothing
(:func:`already_handed_off`). An abort wins over the hand-off: the tracker's
completion write and the sender's row write are both refused on a row that reads
ABORTED, and the run that follows is not queued. Whenever the run that follows
is not queued (an abort, a refusal, a request the tracker cannot read, a run
that failed after its routing step), the routing record is moved into the
history entry ``rerun_by_routing_not_run`` and removed from the row
(:func:`abandon`).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Literal, Mapping, Optional, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from idp_common.stored_pages import PAGES_STORED_ATTRIBUTES

from .eligibility import Eligibility, EligibilityContext, ReprocessRequest, check
from .mode import ProcessingMode, resolve_processing_mode
from .models import ROUTING_RERUN_STARTS, RunKind, RunPlan, encode
from .sender import EVENT_DOCUMENT_RUN_REQUESTED, send_run

logger = logging.getLogger(__name__)

__all__ = [
    "ABORTED_MESSAGE",
    "HISTORY_EVENT",
    "HISTORY_EVENT_NOT_RUN",
    "NOT_RUN_ABORTED",
    "NOT_RUN_UNREADABLE",
    "OUTPUT_KEY",
    "OVERRIDES_REFUSED",
    "PLAN_REFUSED",
    "RECORD_ATTRIBUTE",
    "RerunAborted",
    "RerunRefused",
    "RerunRequest",
    "RerunSuperseded",
    "RoutingRerunSender",
    "abandon",
    "already_handed_off",
    "read_record",
    "release_hand_off",
    "request_for",
    "rerun_check",
    "rerun_of",
    "rerun_token",
    "store_record",
]

#: The key of the execution output that carries the request.
OUTPUT_KEY = "rerun"
#: The document history event the run left behind records.
HISTORY_EVENT = "rerun_by_routing"
#: The document history event of a routing record whose run was not queued.
HISTORY_EVENT_NOT_RUN = "rerun_by_routing_not_run"
#: Why the run that follows was not queued (``reason`` of that entry), besides a
#: refusal's eligibility code and the status of a run that did not succeed.
NOT_RUN_ABORTED = "aborted"
NOT_RUN_UNREADABLE = "unreadable"
#: The stored-document prefix of the message.
MESSAGE_PREFIX = "routing_rerun"
#: Where the run's profile came from: the routing rule named it
#: (``prefix_mappings.SOURCE_ROUTING_RULE``).
_CONFIG_SOURCE = "routing-rule"
#: The attributes the sender's row write owns: the status, the profile the run
#: that follows is pinned to, and the outputs it cleared. Everything else (the
#: metering the tracker wrote, the timings, the review and scan attributes) is
#: left as its writer left it.
_REQUEUE_ATTRIBUTES = (
    "ObjectStatus",
    "WorkflowStatus",
    "ConfigVersion",
    "ConfigRevision",
    "ConfigSource",
    "ConfigMappingPrefix",
    "Sections",
    "ConfidenceAlertCount",
    "MissingRequiredFieldCount",
    "ProcessingIssueCount",
    "HasProcessingIssues",
    "ConfigOverrides",
    *PAGES_STORED_ATTRIBUTES,
)
#: The tracking-row attribute that holds the routing record until the run that
#: follows is queued: ``{"token": <resubmit token>, "routed_by": {...}}``.
RECORD_ATTRIBUTE = "RoutingRerun"
#: Refusal codes of the sender's own checks (``RerunRefused.code``): overrides
#: that do not apply to the run, and a plan that cannot be built or sent.
OVERRIDES_REFUSED = "OVERRIDES_REFUSED"
PLAN_REFUSED = "PLAN_REFUSED"


#: The ``message`` of a routing record dropped because the document was aborted.
ABORTED_MESSAGE = (
    "The document was aborted before the run a routing rule asked for was queued."
)


class RerunRefused(Exception):
    """The document cannot run again where the routing rule says, now."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class RerunAborted(Exception):
    """The document was aborted before the run that follows was queued.

    The abort stands: nothing was queued, and the routing record was moved into
    the history.
    """


class RerunSuperseded(Exception):
    """Another run started on the row while this request was being queued.

    A delivery of the same event handled it already. Nothing is queued, and the
    row is not written. The outputs cleared in S3 before the write was refused
    stay cleared.
    """


class RerunRequest(BaseModel):
    """What the routing step asked for: the ``rerun`` block of the output.

    Only what queueing the next run needs, and no value the routing rule read:
    the routing record stays on the tracking row (``record``).
    """

    model_config = ConfigDict(extra="forbid")

    start_at: str
    #: The profile to run under; ``""`` keeps the document's profile and revision.
    profile: str = ""
    #: Settings changed for the run that follows, by dotted key. Left out of the
    #: block while empty, so a request without them is written as before.
    overrides: Dict[str, Any] = Field(default_factory=dict)
    run_kind: Literal["routing_rerun"] = RunKind.ROUTING_RERUN.value
    #: The resubmit token the queue processor names the next execution after
    #: (:func:`rerun_token`).
    token: str
    #: Where the routing record is: the tracking-row attribute.
    record: str = RECORD_ATTRIBUTE

    @model_serializer(mode="wrap")
    def _omit_empty_overrides(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        if isinstance(data, dict) and not data.get("overrides"):
            data.pop("overrides", None)
        return data

    def describe(self) -> str:
        """Where and how the document runs again, for a message: the start, the
        profile, and the override keys without their values."""
        parts = [f"from {self.start_at}"]
        if self.profile:
            parts.append(f"under the profile '{self.profile}'")
        if self.overrides:
            parts.append(f"with overrides of {', '.join(sorted(self.overrides))}")
        return " ".join(parts)


def request_for(
    start_at: str,
    profile: str,
    execution_arn: str,
    overrides: Optional[Mapping[str, Any]] = None,
) -> RerunRequest:
    """The request the routing step of ``execution_arn`` puts in the output."""
    return RerunRequest(
        start_at=start_at,
        profile=profile,
        overrides=dict(overrides or {}),
        token=rerun_token(execution_arn),
    )


def store_record(
    document_service: Any, object_key: str, token: str, routed_by: Mapping[str, Any]
) -> None:
    """Keep the routing record on the document's tracking row, under ``token``.

    One targeted write, so it races no whole-document write. A retry of the
    routing step writes the same record again.

    Raises:
        DynamoDBError: the row could not be written; the state retries.
    """
    document_service.update_review_attributes(
        object_key, {RECORD_ATTRIBUTE: {"token": token, "routed_by": dict(routed_by)}}
    )


def _row_hand_off(document_service: Any, object_key: str) -> Mapping[str, Any]:
    """The row's routing record, execution, status and profile, read
    consistently: ``{}`` when there is no row."""
    item = document_service.client.get_item(
        {"PK": f"doc#{object_key}", "SK": "none"},
        consistent_read=True,
        projection_expression="#r, #a, #s, #p",
        expression_attribute_names={
            "#r": RECORD_ATTRIBUTE,
            "#a": "WorkflowExecutionArn",
            "#s": "ObjectStatus",
            "#p": "ConfigVersion",
        },
    )
    return item or {}


def _stored_record(row: Mapping[str, Any], token: str) -> Optional[Mapping[str, Any]]:
    stored = row.get(RECORD_ATTRIBUTE)
    if not isinstance(stored, Mapping) or stored.get("token") != token:
        return None
    return stored


def read_record(document_service: Any, object_key: str, token: str) -> Dict[str, Any]:
    """The routing record the request with ``token`` left on the row, or ``{}``.

    ``{}`` when there is none (a repeat after the sender removed it) or it belongs
    to another request.
    """
    return _routed_by_of(
        _stored_record(_row_hand_off(document_service, object_key), token)
    )


def _routed_by_of(stored: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    routed_by = (stored or {}).get("routed_by")
    if not isinstance(routed_by, Mapping):
        return {}
    from idp_common.dynamodb.service import convert_decimals_to_native

    return cast(Dict[str, Any], convert_decimals_to_native(dict(routed_by)))


def rerun_of(output_data: Any) -> Optional[RerunRequest]:
    """The request an execution's output carries, or ``None`` when it has none.

    An output that carries a block this code cannot read is logged and read as
    none: the run then ends as the status the state machine set says.
    """
    if not isinstance(output_data, Mapping):
        return None
    block = output_data.get(OUTPUT_KEY)
    if not isinstance(block, Mapping):
        return None
    try:
        return RerunRequest.model_validate(dict(block))
    except ValueError as error:
        logger.error("event=routing_rerun_unreadable error=%s", error)
        return None


def rerun_token(execution_arn: str) -> str:
    """The resubmit token of the run an execution asks for.

    The queue processor names the execution after it, so the same request sent
    again (a redelivered tracker event) starts no second run.
    """
    from idp_common.utils.execution_names import resubmit_token

    return resubmit_token(MESSAGE_PREFIX, execution_arn)


def _context(document: Any, manager: Any) -> EligibilityContext:
    """The eligibility context of one document, its configuration reads memoized."""
    modes: Dict[Any, ProcessingMode] = {}
    published: Dict[str, Optional[int]] = {}

    def mode_for(profile: Optional[str], revision: Optional[int]) -> ProcessingMode:
        key = (profile, revision)
        if key not in modes:
            modes[key] = resolve_processing_mode(
                manager, profile or "default", revision
            )
        return modes[key]

    def published_revision(profile: str) -> Optional[int]:
        if profile not in published:
            published[profile] = manager.resolve_published_revision(profile)
        return published[profile]

    return EligibilityContext(
        load_document=lambda key: document,
        mode_for=mode_for,
        published_revision=published_revision,
    )


def _keeps_its_profile(document: Any, profile: str) -> bool:
    """Whether the run stays under the document's profile: none is named, or the
    one named is the document's."""
    return not profile or profile == getattr(document, "config_version", None)


def _eligibility(
    document: Any, start_at: str, profile: str, context: EligibilityContext
) -> Eligibility:
    """The reprocess eligibility answer for the run. A run that keeps its profile
    is checked at the revision the document is pinned to, which it keeps."""
    keeps = _keeps_its_profile(document, profile)
    answer = check(
        ReprocessRequest(
            object_key=document.input_key,
            start=start_at,
            version=None if keeps else profile,
            revision=getattr(document, "config_revision", None) if keeps else None,
            kind=RunKind.ROUTING_RERUN,
        ),
        context,
    )
    if answer.ok and answer.start not in ROUTING_RERUN_STARTS:
        # In Blueprint mode classification and extraction mean the beginning,
        # which a rerun does not go back to: it keeps the document's OCR.
        return Eligibility(
            ok=False,
            code="STEP_NOT_IN_MODE",
            message=(
                f"The document's processing mode has no {start_at} step to start "
                f"again at."
            ),
            start=answer.start,
            mode=answer.mode,
            document=document,
        )
    return answer


def _overrides_refusal(
    overrides: Mapping[str, Any],
    start_at: str,
    document: Any,
    profile: str,
    context: EligibilityContext,
) -> str:
    """Why the overrides cannot be applied to a run from ``start_at``, as a
    sentence; ``""`` when they can (``config.run_overrides.override_problem``, and
    ``hook_only_problem`` for the revision the run will be pinned to)."""
    if not overrides:
        return ""
    from idp_common.config.run_overrides import hook_only_problem, override_problem

    problem = override_problem(overrides, start_at)
    if not problem:
        if _keeps_its_profile(document, profile):
            pin = (
                getattr(document, "config_version", None),
                getattr(document, "config_revision", None),
            )
        else:
            pin = (profile, context.published_revision(profile))
        problem = hook_only_problem(context.mode_for(*pin).config, overrides)
    return f"{problem[:1].upper()}{problem[1:]}." if problem else ""


def rerun_check(document: Any, manager: Any) -> Callable[..., str]:
    """``check(start_at, profile, overrides)`` for one document: why it cannot run
    again from ``start_at`` under ``profile`` with ``overrides``, or ``""`` when it
    can.

    The reprocess eligibility rules of a later start under another profile
    (``eligibility.check`` with the kind ``routing_rerun``): the outputs the
    start reads are there, and the profile, at its published revision, can be
    read, processes in the document's mode and has no preprocessing hook. With no
    profile, or the document's own, the run keeps its pinned revision. A start
    that would be the beginning in the document's mode is refused too, and so are
    overrides a save would refuse.

    ``manager`` is a ``ConfigurationManager``.
    """
    context = _context(document, manager)

    def answer(
        start_at: str, profile: str, overrides: Optional[Mapping[str, Any]] = None
    ) -> str:
        found = _eligibility(document, start_at, profile, context)
        if not found.ok:
            return found.message
        return _overrides_refusal(
            overrides or {}, found.start, document, profile, context
        )

    return answer


def already_handed_off(
    document_service: Any, object_key: str, execution_arn: str
) -> bool:
    """Whether the request of an execution was handled already.

    True when the row holds no routing record of this execution's request, which
    is removed once the run that follows is queued (or once it is known it will
    not be), or when the row names another execution. The event is then a
    redelivery of one handled before, and writing the row again would clear the
    outputs and queue the document again under the run that follows.

    Keyed on the request's resubmit token rather than on the execution the row
    names: the row names the old execution until the run that follows starts.
    """
    # Strongly consistent: an eventual read can miss the removal just written.
    row = _row_hand_off(document_service, object_key)
    current = row.get("WorkflowExecutionArn")
    if current and current != execution_arn:
        return True
    return _stored_record(row, rerun_token(execution_arn)) is None


def drop_record(document_service: Any, object_key: str, token: str) -> None:
    """Remove the routing record of the request with ``token`` from the row.

    Only that request's: a record another execution stored is kept. Best effort:
    a failure is logged, and the record stays until the row is written again.
    """
    from idp_common.dynamodb.client import CONDITIONAL_CHECK_FAILED

    try:
        document_service.client.update_item(
            key={"PK": f"doc#{object_key}", "SK": "none"},
            update_expression="REMOVE #r",
            expression_attribute_names={"#r": RECORD_ATTRIBUTE, "#t": "token"},
            expression_attribute_values={":t": token},
            return_values="NONE",
            condition_expression="#r.#t = :t",
        )
    except Exception as error:  # noqa: BLE001 — see the docstring
        if getattr(error, "error_code", None) == CONDITIONAL_CHECK_FAILED:
            return
        logger.warning("event=routing_rerun_record_not_removed", exc_info=True)


def release_hand_off(
    document_service: Any, history_store: Any, object_key: str
) -> None:
    """Give up a request still waiting on the row, before a person's run replaces it.

    A run that ended for a ``run_from`` outcome is handed off when its event
    arrives, which can be late (a redelivery, a dead-letter queue redrive). If the
    document was aborted and then queued again meanwhile, the late event must not
    take that run over. With the record gone, :func:`already_handed_off` answers
    that the request was handled. A start that recreates the row needs no call.

    The record of an aborted document goes into ``rerun_by_routing_not_run``, as
    its event would have recorded it. Nothing is written when the row has no
    record. A failed read or removal raises, so the caller queues nothing.
    """
    row = _row_hand_off(document_service, object_key)
    stored = row.get(RECORD_ATTRIBUTE)
    if not isinstance(stored, Mapping):
        return
    execution_arn = str(row.get("WorkflowExecutionArn") or "")
    if (
        row.get("ObjectStatus") == "ABORTED"
        and execution_arn
        and stored.get("token") == rerun_token(execution_arn)
    ):
        abandon(
            document_service,
            history_store,
            object_key,
            execution_arn,
            reason=NOT_RUN_ABORTED,
            message=ABORTED_MESSAGE,
            from_profile=row.get("ConfigVersion"),
            keep_record=True,
        )
    document_service.remove_attributes(object_key, [RECORD_ATTRIBUTE])
    logger.info("event=routing_rerun_released; another run replaces it")


def abandon(
    document_service: Any,
    history_store: Any,
    object_key: str,
    execution_arn: str,
    *,
    reason: str,
    message: str,
    request: Optional[RerunRequest] = None,
    from_profile: Optional[str] = None,
    run_id: Optional[str] = None,
    at_ms: Optional[int] = None,
    keep_record: bool = False,
) -> bool:
    """Drop the routing record of a request whose run will not be queued.

    The record of the execution's request is moved into the history entry
    ``rerun_by_routing_not_run``, with ``reason`` (``NOT_RUN_*``, a refusal's
    eligibility code, or the status of a run that did not succeed) and
    ``message``, and removed from the row. Keyed on the request, like
    ``rerun_by_routing``, so a repeat writes the same entry. Nothing is recorded
    when there is neither a record nor a ``request``.

    With ``keep_record`` the history entry is written and the record stays on the
    row: the caller still has a write to make that can fail, and a redelivered
    event is taken for a stale one once the record is gone
    (:func:`already_handed_off`). The caller then calls :func:`drop_record`.

    Returns whether there was a record or a request. Never raises.
    """
    token = rerun_token(execution_arn)
    try:
        stored = _stored_record(_row_hand_off(document_service, object_key), token)
    except Exception:  # noqa: BLE001 — a record that cannot be read is kept
        logger.warning("event=routing_rerun_record_unreadable", exc_info=True)
        return request is not None
    if stored is None and request is None:
        return False
    routed_by = _routed_by_of(stored)
    logger.warning(
        "event=routing_rerun_not_run reason=%s start_at=%s to_profile=%s",
        reason,
        request.start_at if request else routed_by.get("start_at", "-"),
        (request.profile if request else routed_by.get("to_profile")) or "-",
    )
    if history_store is not None:
        try:
            from idp_common.document_history import DocumentHistoryEntry

            details: Dict[str, Any] = {
                "start_at": request.start_at if request else routed_by.get("start_at"),
                "from_profile": from_profile,
                "to_profile": (request.profile or None)
                if request
                else routed_by.get("to_profile"),
                "overrides": (dict(request.overrides) or None)
                if request
                else routed_by.get("overrides"),
                "routed_by": dict(routed_by) or None,
                "reason": reason,
                "message": message,
            }
            history_store.record(
                DocumentHistoryEntry.new(
                    object_key,
                    HISTORY_EVENT_NOT_RUN,
                    source="doc",
                    source_id=token,
                    run_id=run_id,
                    details={k: v for k, v in details.items() if v is not None},
                    now_ms=at_ms,
                )
            )
        except Exception:  # noqa: BLE001 — the record is dropped either way
            logger.warning("event=routing_rerun_history_failed", exc_info=True)
    if not keep_record:
        drop_record(document_service, object_key, token)
    return True


class RoutingRerunSender:
    """Queues the run a ``run_from`` outcome asked for, once the old run has ended.

    Args:
        document_service: the tracking-table service (``DocumentDynamoDBService``).
        sqs_client: the client the message is sent with.
        queue_url: the document queue.
        s3: the S3 client that deletes the outputs the run produces again.
        input_bucket, output_bucket, working_bucket: the stack's buckets. The
            document is stored in the working bucket, with a reference in the
            message.
        config_manager: a ``ConfigurationManager``, for the profile checks.
        history_store: the document history (``DocumentHistoryStore``), or
            ``None`` to record nothing. The field edits of section results the
            run deletes are copied there first, as a reprocess does.
    """

    def __init__(
        self,
        *,
        document_service: Any,
        sqs_client: Any,
        queue_url: str,
        s3: Any,
        input_bucket: str,
        output_bucket: str,
        working_bucket: Optional[str],
        config_manager: Any,
        history_store: Any = None,
    ):
        self._documents = document_service
        self._sqs = sqs_client
        self._queue_url = queue_url
        self._s3 = s3
        self._input_bucket = input_bucket
        self._output_bucket = output_bucket
        self._working_bucket = working_bucket
        self._manager = config_manager
        self._history = history_store

    def send(
        self,
        object_key: str,
        request: RerunRequest,
        *,
        execution_arn: str,
        run_id: Optional[str] = None,
        at_ms: Optional[int] = None,
    ) -> str:
        """Queue the run, record it, and return the message id.

        In this order: the tracking row and the routing record the routing step
        left on it are read, consistently; the request is checked again, its
        overrides included; the plan is built, carrying the overrides; the
        outputs of the start step and later are cleared and the row written under
        the profile, with the overrides (``ConfigOverrides``); the message is
        sent; the run left behind records ``rerun_by_routing`` with the routing
        record and the overrides (``run_id`` and ``at_ms`` are that run's, so a
        repeat writes the same entry); the record is removed from the row.

        A request with no profile, or the document's own, keeps the profile, the
        revision it is pinned to and where they came from. One with another
        profile runs under that profile's published revision.

        The row write sets only what the sender owns (the status, the profile,
        the overrides and the cleared outputs), and lands only while the row is
        not ABORTED and names no other execution. An abort therefore wins: read
        before the write or refusing it, it stops the hand-off.

        The token is the one ``execution_arn`` gives, which the routing step
        put in the request.

        Raises:
            RerunRefused: the document cannot run again there now, or the plan
                cannot carry what the request asks for. Nothing was changed. The
                routing record was copied into the history and stays on the row
                until the caller has failed the document and calls
                :func:`drop_record`, so a repeat after a failed write is not
                taken for a stale event.
            RerunAborted: the document was aborted. Nothing was queued; the
                routing record was moved into the history. An abort that
                landed after the outputs were cleared in S3 leaves them cleared.
            RerunSuperseded: another run started on the row meanwhile. Nothing
                was queued or recorded. The outputs cleared in S3 stay cleared.
            LookupError: the document has no tracking row.
        """
        from idp_common.dynamodb.client import CONDITIONAL_CHECK_FAILED
        from idp_common.models import Status
        from idp_common.utils.execution_names import RESUBMIT_TOKEN_ATTRIBUTE

        token = rerun_token(execution_arn)
        if request.token != token:
            logger.warning("event=routing_rerun_token_mismatch; using the execution's")
        # Consistent: the tracker wrote the row a moment ago, and an eventual
        # read can return it as the run started, with that run's metering only.
        document = self._documents.get_document(
            object_key, with_policy_rule_validation=True, consistent_read=True
        )
        if document is None:
            raise LookupError(f"{object_key} has no tracking row to run again")
        routed_by = read_record(self._documents, object_key, token)
        from_profile = getattr(document, "config_version", None)
        keeps = _keeps_its_profile(document, request.profile)

        def not_run(reason: str, message: str) -> None:
            abandon(
                self._documents,
                self._history,
                object_key,
                execution_arn,
                reason=reason,
                message=message,
                request=request,
                from_profile=from_profile,
                run_id=run_id,
                at_ms=at_ms,
                # A refusal is finished by the caller, which fails the document
                # and then drops the record. An abort needs no more writes.
                keep_record=reason != NOT_RUN_ABORTED,
            )

        if document.status == Status.ABORTED:
            not_run(NOT_RUN_ABORTED, ABORTED_MESSAGE)
            raise RerunAborted(object_key)
        context = _context(document, self._manager)
        answer = _eligibility(document, request.start_at, request.profile, context)
        if not answer.ok:
            not_run(answer.code, answer.message)
            raise RerunRefused(answer.code, answer.message)
        refusal = _overrides_refusal(
            request.overrides, answer.start, document, request.profile, context
        )
        if refusal:
            not_run(OVERRIDES_REFUSED, refusal)
            raise RerunRefused(OVERRIDES_REFUSED, refusal)
        try:
            plan = RunPlan(
                kind=RunKind.ROUTING_RERUN,
                start=answer.start,
                sections=list(answer.sections),
                overrides=dict(request.overrides),
            )
            encode(plan)
        except ValueError as error:
            # Too many sections and overrides for one message, or a value the
            # plan does not carry.
            message = f"The run cannot be queued: {error}"
            not_run(PLAN_REFUSED, message)
            raise RerunRefused(PLAN_REFUSED, message) from error

        from .clearing import requeue_for_later_start

        try:
            requeue_for_later_start(
                document,
                answer.start,
                sections=answer.sections,
                document_service=self._documents,
                s3=self._s3,
                input_bucket=self._input_bucket,
                output_bucket=self._output_bucket,
                version=from_profile if keeps else request.profile,
                # The revision the check judged: the pinned one when the run keeps
                # its profile, else the named profile's published one.
                revision=(
                    getattr(document, "config_revision", None)
                    if keeps
                    else context.published_revision(request.profile)
                ),
                source=getattr(document, "config_source", None)
                if keeps
                else _CONFIG_SOURCE,
                mapping_prefix=(
                    getattr(document, "config_mapping_prefix", None) if keeps else None
                ),
                overrides=plan.overrides,
                before_delete=lambda uri: self._carry_edits(object_key, uri),
                write_options={
                    "unless_status": Status.ABORTED,
                    "same_execution": execution_arn,
                    "only": _REQUEUE_ATTRIBUTES,
                },
            )
        except Exception as error:
            if getattr(error, "error_code", None) != CONDITIONAL_CHECK_FAILED:
                raise
            current = self._documents.get_document(object_key, consistent_read=True)
            if current is not None and current.status == Status.ABORTED:
                # Aborted between the read above and the write. The outputs
                # cleared in S3 stay cleared; the row keeps the abort.
                not_run(NOT_RUN_ABORTED, ABORTED_MESSAGE)
                raise RerunAborted(object_key) from error
            # Another run has the row. The outputs cleared in S3 stay cleared
            # here too; the row is as that run wrote it.
            raise RerunSuperseded(object_key) from error
        message_id = send_run(
            self._sqs,
            self._queue_url,
            document=document,
            plan=plan,
            event_type=EVENT_DOCUMENT_RUN_REQUESTED,
            working_bucket=self._working_bucket,
            prefix=MESSAGE_PREFIX,
            extra_attributes={RESUBMIT_TOKEN_ATTRIBUTE: token},
        )
        from idp_common.config.run_overrides import key_names

        logger.info(
            "event=routing_rerun_queued start_at=%s to_profile=%s overrides=%s "
            "message=%s",
            plan.start,
            request.profile or "-",
            key_names(plan.overrides),
            message_id,
        )
        self._record(
            object_key,
            request,
            plan,
            routed_by=routed_by,
            from_profile=from_profile,
            to_profile=None if keeps else request.profile,
            token=token,
            run_id=run_id,
            at_ms=at_ms,
        )
        drop_record(self._documents, object_key, token)
        return message_id

    def _carry_edits(self, object_key: str, uri: str) -> None:
        if self._history is None:
            return
        from idp_common.document_history import carry_section_edits

        carry_section_edits(self._s3, self._history, object_key, [uri])

    def _record(
        self,
        object_key: str,
        request: RerunRequest,
        plan: RunPlan,
        *,
        routed_by: Mapping[str, Any],
        from_profile: Optional[str],
        to_profile: Optional[str],
        token: str,
        run_id: Optional[str],
        at_ms: Optional[int],
    ) -> None:
        """``rerun_by_routing`` on the run left behind. Never raises.

        ``to_profile`` is ``None`` when the run keeps the document's profile. The
        overrides are the plan's, keys and values.
        """
        if self._history is None:
            return
        try:
            from idp_common.document_history import DocumentHistoryEntry

            details: Dict[str, Any] = {
                "start_at": plan.start,
                "from_profile": from_profile,
                "to_profile": to_profile,
                "overrides": dict(plan.overrides) or None,
                "routed_by": dict(routed_by) or None,
            }
            self._history.record(
                DocumentHistoryEntry.new(
                    object_key,
                    HISTORY_EVENT,
                    # Keyed on the request, which is one per execution.
                    source="doc",
                    source_id=token,
                    run_id=run_id,
                    details={k: v for k, v in details.items() if v is not None},
                    now_ms=at_ms,
                )
            )
        except Exception:  # noqa: BLE001 — the run is queued; history is best effort
            logger.warning("event=routing_rerun_history_failed", exc_info=True)
