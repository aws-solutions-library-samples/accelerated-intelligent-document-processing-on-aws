# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The run a routing rule's ``run_from`` action asks for.

The Review Routing step answers ``rerun`` when the outcome that applies is a
``run_from`` action: run the document again from a step, under another
configuration profile. The state machine ends the run there, the way a review
hold ends it, and puts what the tracker needs to queue the next run in the
execution output under ``rerun`` (:class:`RerunRequest`): the step, the profile,
the run kind, the resubmit token and where the routing record is. The workflow
tracker reads it when the run has ended and queues the run that follows
(:class:`RoutingRerunSender`), after its own write of the tracking row, so
nothing the old run writes can overwrite the queued document.

The routing record (``review_queues.models.RoutedBy``) holds the values the
routing rule read, which can be extracted values. It never travels through the
execution: the routing step stores it on the document's tracking row
(:func:`store_record`, the attribute ``RoutingRerun``), where the document's own
access rules apply, and the sender moves it into the history entry of the run
left behind and removes it from the row.

The run that follows has the kind ``routing_rerun``. It keeps the document's id,
input key and tracking row, the output of the steps before its start (OCR
always) and the document's metering, which the queue processor carries into the
run's baseline. The run left behind gets the document history entry
``rerun_by_routing``.

Both halves ask :func:`rerun_check` whether the document can run again there:
the routing step before it ends the run, and the sender before it queues the
next one, since the profile can change in between.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Literal, Mapping, Optional, cast

from pydantic import BaseModel, ConfigDict

from .eligibility import Eligibility, EligibilityContext, ReprocessRequest, check
from .mode import ProcessingMode, resolve_processing_mode
from .models import ROUTING_RERUN_STARTS, RunKind, RunPlan, encode
from .sender import EVENT_DOCUMENT_RUN_REQUESTED, send_run

logger = logging.getLogger(__name__)

__all__ = [
    "HISTORY_EVENT",
    "OUTPUT_KEY",
    "RECORD_ATTRIBUTE",
    "RerunRefused",
    "RerunRequest",
    "RoutingRerunSender",
    "followed_by_another_run",
    "read_record",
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
#: The stored-document prefix of the message.
MESSAGE_PREFIX = "routing_rerun"
#: Whether the run's profile was chosen for it: the routing rule named it.
_CONFIG_SOURCE = "explicit-request"
#: The tracking-row attribute that holds the routing record until the run that
#: follows is queued: ``{"token": <resubmit token>, "routed_by": {...}}``.
RECORD_ATTRIBUTE = "RoutingRerun"


class RerunRefused(Exception):
    """The document cannot run again where the routing rule says, now."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class RerunRequest(BaseModel):
    """What the routing step asked for: the ``rerun`` block of the output.

    Only what queueing the next run needs, and no value the routing rule read:
    the routing record stays on the tracking row (``record``).
    """

    model_config = ConfigDict(extra="forbid")

    start_at: str
    profile: str
    run_kind: Literal["routing_rerun"] = RunKind.ROUTING_RERUN.value
    #: The resubmit token the queue processor names the next execution after
    #: (:func:`rerun_token`).
    token: str
    #: Where the routing record is: the tracking-row attribute.
    record: str = RECORD_ATTRIBUTE


def request_for(start_at: str, profile: str, execution_arn: str) -> RerunRequest:
    """The request the routing step of ``execution_arn`` puts in the output."""
    return RerunRequest(
        start_at=start_at, profile=profile, token=rerun_token(execution_arn)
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


def read_record(document_service: Any, object_key: str, token: str) -> Dict[str, Any]:
    """The routing record the request with ``token`` left on the row, or ``{}``.

    ``{}`` when there is none (a repeat after the sender removed it) or it belongs
    to another request.
    """
    item = document_service.client.get_item(
        {"PK": f"doc#{object_key}", "SK": "none"},
        consistent_read=True,
        projection_expression="#r",
        expression_attribute_names={"#r": RECORD_ATTRIBUTE},
    )
    stored = (item or {}).get(RECORD_ATTRIBUTE)
    if not isinstance(stored, Mapping) or stored.get("token") != token:
        return {}
    routed_by = stored.get("routed_by")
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


def _eligibility(
    document: Any, start_at: str, profile: str, context: EligibilityContext
) -> Eligibility:
    answer = check(
        ReprocessRequest(
            object_key=document.input_key,
            start=start_at,
            version=profile,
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


def rerun_check(document: Any, manager: Any) -> Callable[[str, str], str]:
    """``check(start_at, profile)`` for one document: why it cannot run again
    from ``start_at`` under ``profile``, or ``""`` when it can.

    The reprocess eligibility rules of a later start under another profile
    (``eligibility.check`` with the kind ``routing_rerun``): the outputs the
    start reads are there, and the profile, at its published revision, can be
    read, processes in the document's mode and has no preprocessing hook. A start
    that would be the beginning in the document's mode is refused too.

    ``manager`` is a ``ConfigurationManager``.
    """
    context = _context(document, manager)

    def answer(start_at: str, profile: str) -> str:
        found = _eligibility(document, start_at, profile, context)
        return "" if found.ok else found.message

    return answer


def followed_by_another_run(
    document_service: Any, object_key: str, execution_arn: str
) -> bool:
    """Whether the run an execution asked for has started already.

    True when the tracking row names another execution: the event is a
    redelivery of one handled before, and writing the row again would put the
    old run's state over the new one's.
    """
    # Strongly consistent: an eventual read can miss the start just written.
    row = document_service.get_document(object_key, consistent_read=True)
    current = getattr(row, "workflow_execution_arn", None) if row else None
    return bool(current) and current != execution_arn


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
        left on it are read; the request is checked again; the plan is built; the
        outputs of the start step and later are cleared and the row written under
        the new profile; the message is sent; the run left behind records
        ``rerun_by_routing`` with the routing record (``run_id`` and ``at_ms``
        are that run's, so a repeat writes the same entry); the record is removed
        from the row.

        The token is the one ``execution_arn`` gives, which the routing step
        put in the request.

        Raises:
            RerunRefused: the document cannot run again there now. Nothing was
                changed but the record's removal.
            LookupError: the document has no tracking row.
        """
        from idp_common.utils.execution_names import RESUBMIT_TOKEN_ATTRIBUTE

        token = rerun_token(execution_arn)
        if request.token != token:
            logger.warning("event=routing_rerun_token_mismatch; using the execution's")
        document = self._documents.get_document(
            object_key, with_policy_rule_validation=True
        )
        if document is None:
            raise LookupError(f"{object_key} has no tracking row to run again")
        routed_by = read_record(self._documents, object_key, token)
        from_profile = getattr(document, "config_version", None)
        context = _context(document, self._manager)
        answer = _eligibility(document, request.start_at, request.profile, context)
        if not answer.ok:
            self._drop_record(object_key)
            raise RerunRefused(answer.code, answer.message)
        plan = RunPlan(
            kind=RunKind.ROUTING_RERUN,
            start=answer.start,
            sections=list(answer.sections),
        )
        encode(plan)

        from .clearing import requeue_for_later_start

        requeue_for_later_start(
            document,
            answer.start,
            sections=answer.sections,
            document_service=self._documents,
            s3=self._s3,
            input_bucket=self._input_bucket,
            output_bucket=self._output_bucket,
            version=request.profile,
            # The revision the check judged: the profile's published one.
            revision=context.published_revision(request.profile),
            source=_CONFIG_SOURCE,
            mapping_prefix=None,
            before_delete=lambda uri: self._carry_edits(object_key, uri),
        )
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
        logger.info(
            "event=routing_rerun_queued start_at=%s to_profile=%s message=%s",
            plan.start,
            request.profile,
            message_id,
        )
        self._record(
            object_key,
            request,
            plan,
            routed_by=routed_by,
            from_profile=from_profile,
            token=token,
            run_id=run_id,
            at_ms=at_ms,
        )
        self._drop_record(object_key)
        return message_id

    def _drop_record(self, object_key: str) -> None:
        """Remove the routing record from the row. Best effort: it is logged."""
        try:
            self._documents.remove_attributes(object_key, [RECORD_ATTRIBUTE])
        except Exception:  # noqa: BLE001 — the run is decided; the row keeps it
            logger.warning("event=routing_rerun_record_not_removed", exc_info=True)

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
        token: str,
        run_id: Optional[str],
        at_ms: Optional[int],
    ) -> None:
        """``rerun_by_routing`` on the run left behind. Never raises."""
        if self._history is None:
            return
        try:
            from idp_common.document_history import DocumentHistoryEntry

            details: Dict[str, Any] = {
                "start_at": plan.start,
                "from_profile": from_profile,
                "to_profile": request.profile,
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
