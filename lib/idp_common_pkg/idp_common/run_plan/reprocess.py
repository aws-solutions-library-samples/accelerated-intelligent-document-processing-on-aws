# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Running a document again, from the beginning or from a later step.

``ReprocessService`` is the one implementation behind Reprocess, send-back and
restarting a failed run. For each document it checks that the run can start
(``eligibility.check``), decides the configuration the run is pinned to,
withdraws a live review, clears what the run will produce again and queues the
document with a run plan.

The caller authorises the request. The service takes the caller's
``allowed_versions`` and refuses a document or a profile outside them, so a
caller with a configuration scope cannot reach outside it through this code
either.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from pydantic import BaseModel, field_validator

from idp_common import document_attributes
from idp_common.config.prefix_mappings import (
    SOURCE_ACTIVE_PROFILE,
    SOURCE_ATTRIBUTE_MAPPING,
    SOURCE_DOCUMENT_PIN,
    SOURCE_EXPLICIT_REQUEST,
    SOURCE_PREFIX_MAPPING,
    PrefixMappingStore,
    resolve_config_assignment,
)
from idp_common.config_scope import scope_allows
from idp_common.document_versions import delete_current_output_objects
from idp_common.dynamodb.service import (
    REVIEW_HISTORY_ATTRIBUTE,
)
from idp_common.models import Document, Status, attributes_dropped_issue
from idp_common.review_queues.exceptions import ReviewConflict
from idp_common.review_queues.statuses import is_review_finished

from .clearing import requeue_for_later_start
from .eligibility import (
    OTHER_PROFILE_BEGINNING_ONLY,
    OUTPUT_MISSING,
    Eligibility,
    EligibilityContext,
    ReprocessRequest,
    check,
    reviewed_for,
    step_options,
)
from .mode import PIPELINE, ProcessingMode, resolve_processing_mode
from .models import REVIEW_KINDS, RunKind, RunPlan, encode
from .resolver_requests import FAILED, QUEUED, REFUSED
from .restart import SEND_BACK_START
from .routing_rerun import release_hand_off
from .sender import EVENT_DOCUMENT_REPROCESSED, send_run
from .steps import BEGINNING, steps_for_mode

logger = logging.getLogger(__name__)

#: The reason a document is refused when the profile it would be kept on is gone.
PROFILE_NOT_FOUND = "PROFILE_NOT_FOUND"


class _PinRefused(Exception):
    """One document's configuration cannot be decided: it is refused, the others run."""

    code = ""


class _ProfileGone(_PinRefused):
    """The profile a reprocess would keep a document on no longer exists."""

    code = PROFILE_NOT_FOUND


class _MappingDisagrees(_PinRefused):
    """A prefix mapping assigns another profile than the one a later start names."""

    code = OTHER_PROFILE_BEGINNING_ONLY


__all__ = [
    "FAILED",
    "ORIGIN_KINDS",
    "QUEUED",
    "REFUSED",
    "REQUESTED_VIA",
    "SUPERSEDED_BY_REPROCESS",
    "InputObjectMissing",
    "ReprocessOrigin",
    "ReprocessOutcome",
    "ReprocessService",
    "superseded_history_entry",
    "superseded_review_entry",
]

#: The kinds of run this service queues.
ORIGIN_KINDS = frozenset({RunKind.REPROCESS, RunKind.SENT_BACK, RunKind.RESTART_FAILED})

#: The ``action`` of the review-history entry a run records when it supersedes a
#: finished review. The web UI's Review Activity names it (``eventMessageByCode``
#: in ``src/ui/src/components/review-queues/ReviewHistoryModal.tsx``).
SUPERSEDED_BY_REPROCESS = "superseded_by_reprocess"

#: How a request reached the service (``ReprocessOrigin.requested_via``): the REST
#: API the web UI calls, the MCP server acting for a principal, or a direct invoke
#: of the resolver function (the SDK, the CLI, the review queues resolver).
REQUESTED_VIA = frozenset({"api", "mcp", "direct_invoke"})

#: The profile name the queue processor uses when none is active.
_DEFAULT_PROFILE = "default"

#: The sources of a configuration a mapping assigned, profile and revision both.
_MAPPING_SOURCES = frozenset({SOURCE_PREFIX_MAPPING, SOURCE_ATTRIBUTE_MAPPING})

#: ``metrics(name, dimensions)``: how the service publishes a count.
Metrics = Callable[[str, Optional[Dict[str, Any]]], None]


class InputObjectMissing(ValueError):
    """The document's file is not in the input bucket, or cannot be read."""


class ReprocessOutcome(BaseModel):
    """What happened to one document of a request."""

    object_key: str
    status: Literal["QUEUED", "REFUSED", "FAILED"]
    #: The step the run starts at, after aliases and ``resume``.
    start_step: str = ""
    #: An eligibility code when refused; the error's class name when failed.
    reason: str = ""
    message: str = ""


class ReprocessOrigin(BaseModel):
    """Why a run is asked for, when it is not a plain reprocess."""

    kind: RunKind = RunKind.REPROCESS
    #: Who asked: recorded in the review history of a send-back, and of a run
    #: that supersedes a finished review.
    actor: str = ""
    #: How the request arrived, one of ``REQUESTED_VIA``; empty when not known.
    requested_via: str = ""
    #: The review cycle a send-back leaves.
    cycle_id: str = ""
    note: str = ""

    @field_validator("requested_via")
    @classmethod
    def _a_known_route(cls, value: str) -> str:
        if value and value not in REQUESTED_VIA:
            raise ValueError(f"{value!r} is not a route a reprocess arrives by")
        return value

    @field_validator("kind")
    @classmethod
    def _a_kind_this_service_queues(cls, kind: RunKind) -> RunKind:
        if kind not in ORIGIN_KINDS:
            raise ValueError(
                f"a {kind.value} run is not queued through the reprocess service"
            )
        return kind


@dataclass(frozen=True)
class _Pins:
    """The configuration a run is pinned to, and where it came from."""

    version: Optional[str]
    revision: Optional[int]
    source: Optional[str]
    mapping_prefix: Optional[str]


class _Call:
    """What one request reads, read once.

    A batch of documents that share a profile would otherwise repeat the same
    tracking-row, configuration and mapping reads per document, inside API
    Gateway's 29-second integration ceiling.
    """

    def __init__(self, service: "ReprocessService"):
        self._service = service
        self.manager = service._configuration_manager()
        #: The three seams ``resolve_config_assignment`` reads through.
        self.seams: Dict[Any, Any] = {}
        self._documents: Dict[str, Tuple[Any, Optional[Exception]]] = {}
        self._modes: Dict[Tuple[Optional[str], Optional[int]], ProcessingMode] = {}
        self._mappings: Optional[List[Any]] = None
        self._attribute_mappings: Optional[List[Any]] = None

    def document(self, object_key: str) -> Any:
        """The document as the tracking row has it. A failed read raises again."""
        if object_key not in self._documents:
            try:
                # With its policy rule validation result: a run that starts
                # after that stage keeps the result, and `resume` reads it.
                found = self._service._documents.get_document(
                    object_key, with_policy_rule_validation=True
                )
                self._documents[object_key] = (found, None)
            except Exception as error:  # noqa: BLE001 — re-raised to every reader
                self._documents[object_key] = (None, error)
        document, error = self._documents[object_key]
        if error is not None:
            raise error
        return document

    def profile_of(self, object_key: str) -> Optional[str]:
        """The profile a document carries, or ``None`` when it cannot be read."""
        try:
            document = self.document(object_key)
        except Exception as error:  # noqa: BLE001 — "cannot be established"
            logger.error(
                "Could not read the tracking row for a reprocess target, so its "
                "configuration profile cannot be established: %s",
                error,
            )
            return None
        return getattr(document, "config_version", None) if document else None

    def published_revision(self, profile: str) -> Optional[int]:
        if self.manager is None:
            return None
        published = _memo_published(self.manager, self.seams)
        return published(profile) if published else None

    def _active_profile(self) -> str:
        active = _memo_active(self.manager, self.seams)
        return (active() if active else None) or _DEFAULT_PROFILE

    def mode_for(
        self, profile: Optional[str], revision: Optional[int]
    ) -> ProcessingMode:
        """The processing mode of a profile at a revision.

        No profile means the active one, which is what the queue processor pins
        an unpinned document to.
        """
        key = (profile, revision)
        if key not in self._modes:
            if self.manager is None:
                self._modes[key] = ProcessingMode(PIPELINE, None, None, False)
            else:
                self._modes[key] = resolve_processing_mode(
                    self.manager, profile or self._active_profile(), revision
                )
        return self._modes[key]

    def mappings(self) -> List[Any]:
        if self._mappings is None:
            self._mappings = self._service._prefix_mappings(self.manager)
        return self._mappings

    def attribute_mappings(self) -> List[Any]:
        if self._attribute_mappings is None:
            self._attribute_mappings = self._service._attribute_mappings(self.manager)
        return self._attribute_mappings

    def context(self) -> EligibilityContext:
        return EligibilityContext(
            load_document=self.document,
            mode_for=self.mode_for,
            published_revision=self.published_revision,
        )


class ReprocessService:
    """Queues documents to run again.

    Args:
        document_service: the tracking-table service (``DocumentDynamoDBService``).
        sqs_client: the client the message is sent with.
        queue_url: the document queue.
        s3: the S3 client used to check the input object and to delete output.
        input_bucket, output_bucket: the stack's buckets.
        working_bucket: where the document of a later start is stored, with a
            reference in the message. Without one the message carries the
            document itself.
        config_manager_factory: returns a ``ConfigurationManager``, or ``None``
            when no configuration table is wired.
        review_service_factory: returns the review-queue service, or ``None``
            when the stack has no review table.
        metrics: ``metrics(name, dimensions)``, to publish a count.
        retention_days: how long a recreated tracking row is kept.
        indexed_keys_loader: returns the stack's indexed attribute keys
            (``idp_common.attribute_lookup``), so a recreated row's lookup items
            are re-synced. ``None``, or a loader returning nothing, re-syncs none.
        history_store: the document history (``DocumentHistoryStore``), where a
            queued run is recorded (``reprocessed``, and
            ``superseded_by_reprocess`` for a superseded review) and where the
            pre-history field edits of the section results a run deletes are
            copied first. ``None`` builds it from the environment on first use
            (``history_store_from_env``), which records nothing when no table
            is named.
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
        working_bucket: Optional[str] = None,
        config_manager_factory: Optional[Callable[[], Any]] = None,
        review_service_factory: Optional[Callable[[], Any]] = None,
        metrics: Optional[Metrics] = None,
        retention_days: int = 365,
        indexed_keys_loader: Optional[Callable[[], Sequence[str]]] = None,
        history_store: Any = None,
    ):
        self._documents = document_service
        self._indexed_keys_loader = indexed_keys_loader
        self._sqs = sqs_client
        self._queue_url = queue_url
        self._s3 = s3
        self._input_bucket = input_bucket
        self._output_bucket = output_bucket
        self._working_bucket = working_bucket
        self._config_manager_factory = config_manager_factory
        self._review_service_factory = review_service_factory
        self._metrics = metrics
        self._retention_days = retention_days
        self._history_store = history_store
        self._history_resolved = history_store is not None

    # ----- the two operations ------------------------------------------------

    def reprocess(
        self,
        object_keys: Sequence[str],
        *,
        start: str = BEGINNING,
        skip: Sequence[str] = (),
        version: Optional[str] = None,
        revision: Optional[int] = None,
        allowed_versions: Optional[Sequence[str]] = None,
        origin: Optional[ReprocessOrigin] = None,
        revision_guard: Optional[Callable[[str, int], None]] = None,
    ) -> List[ReprocessOutcome]:
        """Queue each document to run again, and say what happened to each.

        Every document is checked, and the configuration of every accepted
        document decided, before any is queued. A refused document is not
        queued and does not stop the others; neither does one whose storage or
        send fails.

        ``version`` and ``revision`` apply to a plain reprocess. A send-back and
        a restart of a failed run keep the revision the document is pinned to.

        A send-back has one start, whatever ``start`` says: classification
        (``SEND_BACK_START``), which is the beginning in Blueprint mode. A document
        that lacks what that start reads is sent back to the beginning.

        ``revision_guard``, when given, is called with ``(profile, revision)`` for
        each document that would run the revision the caller named, once every
        configuration is decided and before any document is queued; it raises
        ``PermissionError`` to refuse the request whole. A revision a prefix or
        attribute mapping supplies is the mapping's, not the caller's, and is not
        passed to it.

        Raises:
            PermissionError: a document, the named profile, or the profile a
                prefix mapping assigns is outside ``allowed_versions``, or
                ``revision_guard`` refused the revision.
            ValueError: a prefix mapping set to refuse a conflicting profile
                governs a document. Nothing is queued in either case.
        """
        origin = origin or ReprocessOrigin()
        chooses = origin.kind == RunKind.REPROCESS
        requested_version = version if chooses else None
        requested_revision = revision if chooses else None
        skip = tuple(skip or ())
        sent_back = origin.kind == RunKind.SENT_BACK
        if sent_back:
            start = SEND_BACK_START

        call = _Call(self)
        self._refuse_outside_scope(
            call, object_keys, requested_version, allowed_versions
        )
        context = call.context()

        # Per document: the answer, or the outcome when the check itself failed.
        checked: List[Tuple[str, Union[Eligibility, ReprocessOutcome]]] = []
        for object_key in object_keys:
            request = ReprocessRequest(
                object_key=object_key,
                start=start,
                skip=skip,
                version=requested_version,
                revision=requested_revision,
                kind=origin.kind,
            )
            try:
                answer = check(request, context)
                if (
                    sent_back
                    and start != BEGINNING
                    and not answer.ok
                    and answer.code == OUTPUT_MISSING
                ):
                    # The page text the start reads is not there, so the
                    # document is sent back to the beginning instead.
                    answer = check(replace(request, start=BEGINNING), context)
                checked.append((object_key, answer))
            except Exception as error:  # noqa: BLE001 — one document, not the batch
                checked.append((object_key, self._failed(object_key, "", error)))

        # Decided for every accepted document before any is queued: a refusal
        # here is for the request, and a part-applied routing policy is harder to
        # reason about than a refused request.
        pins: Dict[str, _Pins] = {}
        gone: Dict[str, _PinRefused] = {}
        for object_key, answer in checked:
            if isinstance(answer, Eligibility) and answer.ok:
                try:
                    pins[object_key] = self._pins_for(
                        call,
                        object_key,
                        answer,
                        requested_version,
                        requested_revision,
                        allowed_versions,
                        chooses,
                    )
                except _PinRefused as refusal:
                    # This document's profile cannot be decided; the others run.
                    gone[object_key] = refusal

        if revision_guard is not None and requested_revision is not None:
            self._guard_requested_revision(
                call, checked, pins, requested_revision, revision_guard
            )

        outcomes: List[ReprocessOutcome] = []
        for object_key, answer in checked:
            if isinstance(answer, ReprocessOutcome):
                outcomes.append(answer)
                continue
            if object_key in gone:
                refusal = gone[object_key]
                logger.warning("Not reprocessing %s: %s", object_key, refusal)
                outcomes.append(
                    ReprocessOutcome(
                        object_key=object_key,
                        status=REFUSED,
                        start_step=answer.start,
                        reason=refusal.code,
                        message=str(refusal),
                    )
                )
                continue
            if not answer.ok:
                logger.warning(
                    "Not reprocessing %s: %s %s",
                    object_key,
                    answer.code,
                    answer.message,
                )
                outcomes.append(
                    ReprocessOutcome(
                        object_key=object_key,
                        status=REFUSED,
                        start_step=answer.start,
                        reason=answer.code,
                        message=answer.message,
                    )
                )
                continue
            try:
                self._queue(object_key, answer, pins[object_key], skip, origin)
            except ReviewConflict as conflict:
                # A send-back of a review that was replaced after the reviewer
                # opened it. Nothing was changed for this document.
                logger.warning("Not reprocessing %s: %s", object_key, conflict)
                outcomes.append(
                    ReprocessOutcome(
                        object_key=object_key,
                        status=REFUSED,
                        start_step=answer.start,
                        reason=conflict.code,
                        message=conflict.message,
                    )
                )
                continue
            except Exception as error:  # noqa: BLE001 — continue with the others
                outcomes.append(self._failed(object_key, answer.start, error))
                continue
            outcomes.append(
                ReprocessOutcome(
                    object_key=object_key, status=QUEUED, start_step=answer.start
                )
            )
        return outcomes

    def options(
        self,
        object_keys: Sequence[str],
        *,
        version: Optional[str] = None,
        revision: Optional[int] = None,
        allowed_versions: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        """For each document: its mode, and the steps a run can start at.

        Reads only. Each entry is ``{"objectKey", "mode", "defaultStep",
        "steps"}``, and each step ``{"id", "available", "skippable",
        "reason"}``, where ``reason`` is the eligibility code that refuses the
        step.
        """
        call = _Call(self)
        self._refuse_outside_scope(call, object_keys, version, allowed_versions)
        context = call.context()
        options = []
        for object_key in object_keys:
            try:
                document = call.document(object_key)
            except Exception:  # noqa: BLE001 — every step then reports the gate
                document = None
            mode = call.mode_for(
                getattr(document, "config_version", None) if document else None,
                getattr(document, "config_revision", None) if document else None,
            )
            request = ReprocessRequest(
                object_key=object_key, version=version, revision=revision
            )
            options.append(
                {
                    "objectKey": object_key,
                    "mode": mode.mode,
                    "defaultStep": BEGINNING,
                    "steps": step_options(
                        document, mode, context, request, steps_for_mode(mode.mode)
                    ),
                }
            )
        return options

    @staticmethod
    def _guard_requested_revision(
        call: _Call,
        checked: Sequence[Tuple[str, Union[Eligibility, ReprocessOutcome]]],
        pins: Mapping[str, _Pins],
        requested_revision: int,
        guard: Callable[[str, int], None],
    ) -> None:
        """Pass each profile the caller's named revision would run on to ``guard``.

        A run whose profile a prefix or attribute mapping assigned (from the
        beginning, or a later start under another profile) runs the mapping's
        revision, so that one is not the caller's. A later start under the
        document's own profile keeps its source but runs the caller's revision, so
        its source says nothing about the revision.
        """
        seen = set()
        for object_key, answer in checked:
            pin = pins.get(object_key)
            if pin is None or not isinstance(answer, Eligibility):
                continue
            if pin.revision != requested_revision:
                continue
            assigned = answer.start == BEGINNING or pin.version != getattr(
                answer.document, "config_version", None
            )
            if assigned and pin.source in _MAPPING_SOURCES:
                continue
            profile = pin.version or call._active_profile()
            if profile in seen:
                continue
            seen.add(profile)
            guard(profile, requested_revision)

    # ----- scope --------------------------------------------------------------

    def _refuse_outside_scope(
        self,
        call: _Call,
        object_keys: Sequence[str],
        version: Optional[str],
        allowed_versions: Optional[Sequence[str]],
    ) -> None:
        """Refuse the request when it reaches outside the caller's scope.

        Both directions, and both fail closed: the profile the documents would
        run under, and the profile each document was last processed under. A
        document whose profile cannot be read cannot be proven in scope.
        """
        if not allowed_versions:
            return
        if version and not scope_allows(allowed_versions, version):
            logger.warning(
                "Rejecting the reprocess: the caller is scoped to %s but requested "
                "version=%r",
                sorted(allowed_versions),
                version,
            )
            raise PermissionError(
                f"Access denied: version '{version}' is not in your allowed scope"
            )
        for object_key in object_keys:
            current = call.profile_of(object_key)
            if not scope_allows(allowed_versions, current):
                logger.warning(
                    "Rejecting the reprocess: a requested document was processed "
                    "under config version %r, and the caller is scoped to %s",
                    current,
                    sorted(allowed_versions),
                )
                raise PermissionError(
                    "Access denied: one or more of the requested documents is "
                    "outside your allowed configuration scope"
                )

    # ----- configuration ------------------------------------------------------

    def _configuration_manager(self) -> Any:
        if self._config_manager_factory is None:
            return None
        return self._config_manager_factory()

    def _pins_for(
        self,
        call: _Call,
        object_key: str,
        answer: Eligibility,
        requested_version: Optional[str],
        requested_revision: Optional[int],
        allowed_versions: Optional[Sequence[str]],
        chooses: bool,
    ) -> _Pins:
        """The configuration one accepted document runs under.

        A reprocess from the beginning that names no profile keeps the
        document's own, for every caller, and reads no mapping. ⚠️ That check
        comes *before* any mapping, and the reason is easy to get backwards: the
        pin exists for exactly the case "no explicit profile was requested",
        which is also the case a mapping would like to fill. Consulting the
        mapping first would let a reprocess move a scoped caller's own document
        out of their scope, and move anyone's document onto a profile whose
        preprocessing hook it never ran under -- a PII-initiating profile in
        "Redact copy and stop" mode deletes the original. A kept profile that no
        longer exists refuses that document (``_refuse_a_deleted_profile``).
        One that names a profile that does not exist is refused the same way.
        One that names an existing profile, and one of a document with no
        recorded profile, are assigned a configuration the way a new upload is:
        see ``_version_for_document``. A later start that names no other
        profile keeps the document's own, at the revision the caller named or
        else the profile's published revision, and reads no mapping. A later
        start under another profile (``eligibility.check`` has checked it has
        the same processing mode and no preprocessing hook) is assigned like a
        start from the beginning that names one, and is refused when a mapping
        assigns a profile other than the one checked
        (``OTHER_PROFILE_BEGINNING_ONLY``). It runs at the named revision, else
        that profile's published revision. A send-back and a restart keep the
        pinned revision.
        """
        document = answer.document
        if chooses and answer.start == BEGINNING:
            # A reprocess that names no profile stays on the document's own
            # (for a scoped caller, `_refuse_outside_scope` has just verified it).
            # Resolving it again could move the document onto whichever profile
            # is active or mapped now, and that profile's preprocessing hook
            # would then run on it: on a PII-initiating profile in "Redact copy
            # and stop" mode, that deletes the original.
            pinned = getattr(document, "config_version", None)
            if pinned and not requested_version:
                # Kept, so no mapping can apply: they are not read, and a mapping
                # table that cannot be read is no reason to report a failure.
                self._refuse_a_deleted_profile(call, object_key, pinned)
                return _Pins(pinned, requested_revision, SOURCE_DOCUMENT_PIN, None)
            if requested_version:
                # A named profile that does not exist would be stamped on the
                # row and fail the run in the queue processor; refuse it here,
                # before anything is written.
                self._refuse_a_deleted_profile(
                    call, object_key, requested_version, named=True
                )
            return _Pins(
                *self._version_for_document(
                    requested_version,
                    requested_revision,
                    object_key,
                    allowed_versions,
                    mappings=call.mappings(),
                    manager=call.manager,
                    seam_cache=call.seams,
                    attributes=getattr(document, "attributes", None),
                    attribute_mappings=(
                        call.attribute_mappings()
                        if getattr(document, "attributes", None)
                        else []
                    ),
                )
            )

        profile = getattr(document, "config_version", None)
        revision = getattr(document, "config_revision", None)
        if chooses and requested_version and requested_version != profile:
            return self._other_profile_later(
                call,
                object_key,
                requested_version,
                requested_revision,
                allowed_versions,
                document,
            )
        if chooses:
            # The revision the eligibility check judged the request against.
            if requested_revision is not None:
                revision = requested_revision
            elif profile:
                published = call.published_revision(profile)
                revision = published if published is not None else revision
        return _Pins(
            profile,
            revision,
            getattr(document, "config_source", None),
            getattr(document, "config_mapping_prefix", None),
        )

    def _other_profile_later(
        self,
        call: _Call,
        object_key: str,
        requested_version: str,
        requested_revision: Optional[int],
        allowed_versions: Optional[Sequence[str]],
        document: Any,
    ) -> _Pins:
        """The pins of a later start under another profile (see ``_pins_for``)."""
        self._refuse_a_deleted_profile(call, object_key, requested_version, named=True)
        version, revision, source, prefix = self._version_for_document(
            requested_version,
            requested_revision,
            object_key,
            allowed_versions,
            mappings=call.mappings(),
            manager=call.manager,
            seam_cache=call.seams,
            attributes=getattr(document, "attributes", None),
            attribute_mappings=(
                call.attribute_mappings()
                if getattr(document, "attributes", None)
                else []
            ),
        )
        if version != requested_version:
            # Eligibility checked the profile asked for; the mapping's was not.
            raise _MappingDisagrees(
                f"Cannot run {object_key!r} again from a later step under "
                f"Configuration Profile {requested_version!r}: the configuration "
                f"prefix mapping for {prefix!r} assigns it {version!r}. Start at "
                f"the beginning, or name {version!r}."
            )
        if revision is None:
            # The revision eligibility judged: the profile's published one.
            revision = call.published_revision(requested_version)
        return _Pins(version, revision, source, prefix)

    def _refuse_a_deleted_profile(
        self, call: _Call, object_key: str, profile: str, *, named: bool = False
    ) -> None:
        """Refuse to keep a document on a profile that no longer exists.

        The run would otherwise fail in the queue processor, which cannot load it.
        Moving the document to another profile instead is what the pin exists to
        prevent, so the document is refused and the message says how to choose one.
        A check that cannot be made (no configuration table, a failed read) keeps
        the pin, as every other configuration read here fails open.

        With ``named``, ``profile`` is the one the caller asked for rather than
        the document's own, and the message says that profile does not exist.
        """
        exists = _memo_exists(call.manager, call.seams)
        if exists is None:
            return
        try:
            present = exists(profile)
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "Could not check that Configuration Profile %r exists (%s); "
                "keeping %s on it",
                profile,
                type(error).__name__,
                object_key,
            )
            return
        if not present and named:
            raise _ProfileGone(
                f"Cannot reprocess {object_key!r} under Configuration Profile "
                f"{profile!r}, which does not exist. Name an existing profile."
            )
        if not present:
            raise _ProfileGone(
                f"Cannot reprocess {object_key!r} under its Configuration Profile "
                f"{profile!r}, which no longer exists. Name a profile to "
                f"reprocess it under another one."
            )

    def _prefix_mappings(self, manager: Any) -> List[Any]:
        """The deployment's config prefix mappings, or ``[]`` if unavailable.

        Fails open, matching ``queue_sender``: reprocessing a document under the
        profile it already has, or under the active one, is a far better outcome
        than refusing the reprocess because a *routing* table could not be read.
        """
        if manager is None:
            # Same signal as a read failure, for the same reason: the two branches
            # produce the identical outcome (no mapping applies) and only one of
            # them was visible.
            logger.error(
                "No configuration table is wired, so no prefix mapping can be "
                "applied on reprocess"
            )
            self._emit("PrefixMappingLookupFailed")
            return []
        try:
            return PrefixMappingStore(manager.table).list()
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Could not read the configuration prefix mappings (%s); reprocessing "
                "without them",
                error,
            )
            self._emit("PrefixMappingLookupFailed")
            return []

    def _attribute_mappings(self, manager: Any) -> List[Any]:
        """The configuration attribute mappings (#1851), or ``[]`` if unavailable.

        Fails open for the reason :meth:`_prefix_mappings` gives.
        """
        if manager is None:
            return []
        try:
            from idp_common.config.attribute_mappings import AttributeMappingStore

            return AttributeMappingStore(manager.table).list()
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Could not read the configuration attribute mappings (%s); "
                "reprocessing without them",
                type(error).__name__,
            )
            self._emit("AttributeMappingLookupFailed")
            return []

    def _version_for_document(
        self,
        requested_version: Optional[str],
        requested_revision: Optional[int],
        object_key: str,
        allowed_versions: Optional[Sequence[str]] = None,
        mappings: Optional[List[Any]] = None,
        manager: Any = None,
        seam_cache: Optional[Dict[Any, Any]] = None,
        attributes: Optional[Mapping[str, Any]] = None,
        attribute_mappings: Optional[List[Any]] = None,
    ) -> Tuple[Optional[str], Optional[int], Optional[str], Optional[str]]:
        """The configuration to reprocess one document under, and where it came from.

        Returns ``(version, revision, source, mapping_prefix)``.

        The order is a precedence chain and each step is there for a different
        reason:

        1. **An explicit ``version`` argument is adjudicated by the mapping, not
           exempt from it.** It is a deliberate choice by an authenticated caller
           and it has already been scope-checked -- but so is a profile named in
           upload metadata, and a mapping's conflict mode is precisely the rule
           for what happens when the two disagree. Returning the request
           unconditionally would make ``mapping`` precedence mean "the mapping
           wins, except on reprocess" and make ``reject`` mean "refuse the
           upload, then accept the same conflict on a re-run" -- so an operator
           could defeat an administrator's routing policy by uploading, letting
           it be refused or overridden, and reprocessing with the profile they
           wanted. The request therefore goes through
           ``resolve_config_assignment`` as the metadata profile, which applies
           the same three modes the upload path applies, including refusing the
           reprocess outright under ``reject``.
        2. **Otherwise a prefix or attribute mapping.** Only a document with no
           recorded profile reaches this step with no ``version``: a reprocess
           that names no profile of a document that has one is pinned to it by
           ``_pins_for`` before this method is called. The resolved profile is
           scope-checked anyway, so the rule holds even if that pin ever stops
           being taken.
        3. **Otherwise unpinned**, and ``queue_processor`` resolves the active
           profile.

        ⚠️ **The revision travels with the profile it belongs to.** Revision
        numbers are per profile, so a caller's ``revision`` argument means
        nothing against a profile the caller did not name. Passing one through
        alongside a mapping-supplied profile would stamp, say, r5 of profile A
        onto profile B. So a mapping supplies both or neither, and ``revision``
        is honoured only where ``version`` came from the caller.
        """
        if requested_version:
            # No mapping set, or no mapping governs this key: the request stands,
            # which is the overwhelmingly common case.
            if not mappings:
                return (
                    requested_version,
                    requested_revision,
                    SOURCE_EXPLICIT_REQUEST,
                    None,
                )

            seam_cache = {} if seam_cache is None else seam_cache
            decided = resolve_config_assignment(
                object_key,
                # The caller's request takes the metadata slot, because it is the
                # same kind of claim -- "process this under X" from whoever
                # initiated it -- and `metadataPrecedence` is the administrator's
                # rule for adjudicating it against the prefix.
                metadata_profile=requested_version,
                metadata_revision=requested_revision,
                mappings=mappings,
                active_profile=_memo_active(manager, seam_cache),
                published_revision=_memo_published(manager, seam_cache),
                profile_exists=_memo_exists(manager, seam_cache),
                allowed_profiles=list(allowed_versions) if allowed_versions else None,
                # A requested profile is the claim, so attribute mappings are not
                # consulted; passed so this call answers ingest's question.
                attributes=attributes,
                attribute_mappings=attribute_mappings,
            )
            if decided.rejected and decided.unresolvable:
                # Refused rather than reprocessed under the caller's profile
                # (#597): the mapping for this prefix names a profile that does
                # not exist, and that is a broken routing rule for the admin to
                # fix, not a contest the request wins by default. Same marker and
                # metric as ingest.
                logger.warning(
                    "Stale prefix mapping for %s: %s", object_key, decided.reason
                )
                self._emit("PrefixMappingUnresolvable")
                raise ValueError(
                    _unresolvable_refusal(object_key, decided.mapping_prefix)
                )
            if decided.rejected:
                self._emit("PrefixMappingRejected")
                logger.warning(
                    "Refusing to reprocess %s: %s", object_key, decided.reason
                )
                # Reworded rather than passed through. The resolver's own reason
                # is written for the ingest path and says the object "carries
                # conflicting upload METADATA" -- true there, and wrong here,
                # where the conflicting profile came from this request rather
                # than from the object. An operator reading it would go looking
                # at the object's metadata for a value that is not on it.
                #
                # The PREFIX, not the profile: a rejected assignment deliberately
                # carries no profile, and the prefix is both available and the
                # actionable half -- it is what the admin edits to change the
                # rule.
                raise ValueError(
                    f"Refused: {object_key!r} is governed by the configuration "
                    f"prefix mapping for {decided.mapping_prefix!r}, which is set "
                    f"to refuse a conflicting profile rather than choose between "
                    f"them. Name the mapping's own profile, reprocess without "
                    f"naming a profile to keep the document's own, or change "
                    f"that mapping's conflict mode."
                )
            if decided.scope_denied:
                # A mapping may resolve a profile outside the caller's scope even
                # though their own request was in scope. Refusing is the same
                # answer the upload path gives.
                logger.warning(
                    "Refusing to reprocess %s: the resolved Configuration Profile "
                    "is outside the caller's configuration scope",
                    object_key,
                )
                raise PermissionError(
                    "Unauthorized: that document's destination is governed by a "
                    "Configuration Profile outside your allowed configuration scope."
                )
            # ⚠️ Emission conditions are `queue_sender`'s, verbatim, and must stay
            # that way. Both emitters feed one dashboard expression
            # (`SEARCH('{<ns>,Prefix} ...')`), so a metric that means "matched the
            # key" at ingest and "won the contest" here makes a prefix under
            # `metadata` precedence show ingest hits and no reprocess hits --
            # which reads as "that prefix is not used on the reprocess path"
            # rather than as two definitions.
            #
            # `Applied` therefore fires whenever a mapping MATCHED, whoever won,
            # and `Conflict` only on an actual disagreement -- an explicit request
            # naming the profile the mapping assigns is agreement, not a conflict.
            if decided.unresolvable:
                # Same marker string the other two emitters log, because
                # PrefixMappingUnresolvableAlarm sends an operator looking for it.
                logger.warning(
                    "Stale prefix mapping for %s: %s", object_key, decided.reason
                )
                self._emit("PrefixMappingUnresolvable")
            if decided.mapping_prefix:
                self._emit("PrefixMappingApplied", {"Prefix": decided.mapping_prefix})
            if decided.conflict:
                self._emit("PrefixMappingConflict", {"Winner": decided.source})
                logger.warning(
                    "Configuration conflict for %s: %s", object_key, decided.reason
                )

            if decided.mapping_prefix and decided.source == SOURCE_PREFIX_MAPPING:
                # The mapping won, so it supplies profile AND revision -- revision
                # numbers are per profile, so the caller's cannot travel.
                logger.info("Reprocess of %s: %s", object_key, decided.reason)
                return (
                    decided.profile,
                    decided.revision,
                    SOURCE_PREFIX_MAPPING,
                    decided.mapping_prefix,
                )
            return (
                requested_version,
                requested_revision,
                SOURCE_EXPLICIT_REQUEST,
                decided.mapping_prefix,
            )

        if not mappings and not (attributes and attribute_mappings):
            # `active-profile`, not an empty source. The profile is left None so
            # the queue processor resolves whatever is active when the document
            # is picked up, but the PROVENANCE is known now and is the whole
            # point of the field: a blank ConfigSource is indistinguishable from
            # a document written before the field existed.
            return None, requested_revision, SOURCE_ACTIVE_PROFILE, None

        seam_cache = {} if seam_cache is None else seam_cache
        assignment = resolve_config_assignment(
            object_key,
            mappings=mappings,
            active_profile=_memo_active(manager, seam_cache),
            published_revision=_memo_published(manager, seam_cache),
            profile_exists=_memo_exists(manager, seam_cache),
            # Scope is evaluated on the RESOLVED profile. For an unscoped caller
            # `allowed_versions` is empty, which `scope_allows` reads as
            # unrestricted.
            allowed_profiles=list(allowed_versions) if allowed_versions else None,
            # The document's stored attributes and the attribute mappings (#1851),
            # so a document with no recorded profile is routed as its upload
            # would be.
            attributes=attributes,
            attribute_mappings=attribute_mappings,
        )
        if assignment.unresolvable:
            # Logged as well as emitted, with the same marker queue_sender uses.
            # The alarm description sends an operator looking for this string,
            # and the metric has two emitters.
            logger.warning(
                "Stale prefix mapping for %s: %s", object_key, assignment.reason
            )
            self._emit("PrefixMappingUnresolvable")
        if assignment.rejected:
            if assignment.mapping_prefix is None and (
                assignment.mapping_attribute or assignment.conflict
            ):
                # An attribute mapping's claim (#1851) refused it: matches naming
                # different profiles, or a mapped profile that does not exist. The
                # resolver's reason names the attribute keys, never their values.
                raise ValueError(f"Cannot reprocess {object_key}: {assignment.reason}")
            # Otherwise only reachable through an unresolvable prefix mapping:
            # with no profile requested there is nothing for a `reject` mapping to
            # conflict with. Refused rather than reprocessed under the active
            # profile (#597).
            raise ValueError(
                _unresolvable_refusal(object_key, assignment.mapping_prefix)
            )
        if assignment.scope_denied or not (
            assignment.mapping_prefix or assignment.mapping_attribute
        ):
            if assignment.scope_denied:
                logger.warning(
                    "Not applying a prefix mapping to %s on reprocess: the mapped "
                    "profile is outside the caller's configuration scope",
                    object_key,
                )
            # Also `active-profile`: no mapping applied, so the document
            # reprocesses the way it would have with none configured. The scope
            # denial is recorded in the log above rather than in the source,
            # deliberately -- the source travels onto the document and is read
            # back by anyone who can see it, so a value meaning "a mapping was
            # refused here" would tell a scoped user that a mapping governs a
            # prefix they cannot see.
            return None, requested_revision, SOURCE_ACTIVE_PROFILE, None

        logger.info("Reprocess of %s: %s", object_key, assignment.reason)
        if assignment.mapping_prefix:
            self._emit("PrefixMappingApplied", {"Prefix": assignment.mapping_prefix})
        if assignment.mapping_attribute:
            # Same condition as `queue_sender`: an attribute mapping's claim
            # decided the profile. Dimensionless, as at ingest.
            self._emit("AttributeMappingApplied")
        # Both, or neither: the mapping's revision, never the caller's.
        return (
            assignment.profile,
            assignment.revision,
            assignment.source,
            assignment.mapping_prefix,
        )

    # ----- queueing -----------------------------------------------------------

    def _queue(
        self,
        object_key: str,
        answer: Eligibility,
        pins: _Pins,
        skip: Sequence[str],
        origin: ReprocessOrigin,
    ) -> str:
        """Queue one accepted document, and return the message id.

        In this order: the plan is built, so a plan that cannot be sent raises
        before anything is changed; the input object is checked; the tracking
        row's review record is read; a live review is withdrawn; the outputs
        are cleared and the tracking row written, with the review history; and
        the message is sent.

        A run that supersedes a finished review records it in the document's
        review history (``superseded_review_entry``). The record is part of the run:
        when it cannot be read or written the document is not queued, and it is
        read before anything is changed so that such a failure changes nothing.
        """
        existing = answer.document
        start = answer.start
        logger.info(
            "Reprocessing document: %s from %s%s%s",
            object_key,
            start,
            f" with version: {pins.version}" if pins.version else "",
            f" r{pins.revision}" if pins.revision is not None else "",
        )
        plan = RunPlan(
            kind=origin.kind,
            start=start,
            skip=sorted(set(skip)),
            sections=list(answer.sections),
            # A send-back asks for the review again, whatever came before.
            reviewed=(
                origin.kind != RunKind.SENT_BACK
                and existing is not None
                and reviewed_for(existing, start)
            ),
            cycle_id=origin.cycle_id if origin.kind in REVIEW_KINDS else "",
        )
        encode(plan)

        head = self._require_input_object(object_key)
        finished = (
            existing is not None
            and not plan.reviewed
            and is_review_finished(getattr(existing, "hitl_status", None))
        )
        # The row is recreated whole from the beginning, so its history is read
        # to be carried over; a later start keeps it and reads it only to record.
        record = (
            self._documents.read_review_record(object_key)
            if existing is not None and (start == BEGINNING or finished)
            else {}
        )
        entries = (
            [
                superseded_review_entry(
                    record,
                    existing,
                    actor=origin.actor,
                    requested_via=origin.requested_via,
                    run_kind=origin.kind,
                    start=start,
                )
            ]
            if finished
            else []
        )
        withdrawn = self._withdraw_review(object_key, origin, start)

        if start == BEGINNING:
            history = list(record.get(REVIEW_HISTORY_ATTRIBUTE) or []) + entries
            document = self._start_over(
                object_key, existing, pins, head, review_history=history
            )
            working_bucket = None
        else:
            if entries:
                # Before the row is written, so a failed append queues nothing.
                self._documents.append_review_history(object_key, entries)
            if withdrawn:
                # The withdrawal removed the review status from the tracking row.
                # This document was read before that, and the row and the run are
                # written from it: its copy would put the status back, and a run
                # that is not held again would end with a review nobody has.
                existing.hitl_status = None
            document = self._start_later(existing, answer, pins)
            working_bucket = self._working_bucket

        message_id = send_run(
            self._sqs,
            self._queue_url,
            document=document,
            plan=plan,
            event_type=EVENT_DOCUMENT_REPROCESSED,
            working_bucket=working_bucket,
            prefix="reprocess",
        )
        logger.info("Successfully reprocessed document: %s", object_key)
        self._record_run(object_key, message_id, plan, pins, origin, entries)
        return message_id

    # ----- document history ---------------------------------------------------

    def _history(self) -> Any:
        """The document history store, or None (nothing is recorded)."""
        if not self._history_resolved:
            from idp_common.document_history import history_store_from_env

            self._history_store = history_store_from_env()
            self._history_resolved = True
        return self._history_store

    def _record_run(
        self,
        object_key: str,
        message_id: str,
        plan: RunPlan,
        pins: _Pins,
        origin: ReprocessOrigin,
        superseded: Sequence[Dict[str, Any]],
    ) -> None:
        """Record the queued run in the document history (best-effort, after the
        send): ``reprocessed`` keyed on the message id, and the review it
        superseded, keyed on its review-history entry's ``historyId``."""
        store = self._history()
        if store is None or not message_id:
            return
        from idp_common.document_history import DocumentHistoryEntry

        details: Dict[str, Any] = {
            "start": plan.start,
            "skip": list(plan.skip),
            "kind": plan.kind.value,
        }
        if pins.version:
            details["version"] = pins.version
        if plan.sections:
            details["sections"] = list(plan.sections)
        store.record(
            DocumentHistoryEntry.new(
                object_key,
                "reprocessed",
                source="doc",
                source_id=str(message_id),
                actor=origin.actor or None,
                cycle_id=plan.cycle_id or None,
                details=details,
            )
        )
        for entry in superseded:
            store.record(superseded_history_entry(object_key, entry))

    def _carry_edits(self, object_key: str, uris: Sequence[Optional[str]]) -> None:
        """Copy the pre-history field edits of section results about to be deleted."""
        store = self._history()
        if store is None:
            return
        from idp_common.document_history import carry_section_edits

        carry_section_edits(self._s3, store, object_key, uris)

    def _require_input_object(self, object_key: str) -> Dict[str, Any]:
        """Check the input object is there, and return what ``head_object`` says."""
        try:
            return self._s3.head_object(Bucket=self._input_bucket, Key=object_key)
        except Exception as error:  # noqa: BLE001
            logger.error(
                "Could not find %s in the input bucket %s: %s",
                object_key,
                self._input_bucket,
                error,
            )
            raise InputObjectMissing(
                f"Document {object_key} not found in S3 bucket {self._input_bucket}"
            ) from error

    def _review_service(self) -> Any:
        if self._review_service_factory is None:
            return None
        return self._review_service_factory()

    def _withdraw_review(
        self,
        object_key: str,
        origin: Optional[ReprocessOrigin] = None,
        start: str = "",
    ) -> bool:
        """Withdraw a live review item before the run (the new run routes again).

        Returns True when a live review was withdrawn.

        A send-back is recorded in the review's history as ``sent_back``, with
        who sent it back, the step the run starts at and the note, and it is
        withdrawn only if the live review is still the cycle the reviewer acted
        on: a review that has been replaced since raises ``ReviewConflict``
        (``CYCLE_CHANGED``) and nothing is changed. Any other reprocess records
        ``withdrawn``.
        """
        service = self._review_service()
        if service is None:
            return False
        try:
            if origin is not None and origin.kind == RunKind.SENT_BACK:
                return bool(
                    service.withdraw(
                        object_key,
                        "sent_back",
                        actor=origin.actor or None,
                        expected_cycle=origin.cycle_id or None,
                        history_event="sent_back",
                        details={"start_step": start, "note": origin.note},
                    )
                )
            return bool(service.withdraw(object_key, "reprocessed"))
        except ReviewConflict:
            raise
        except Exception:
            # The fresh run's routing supersedes a leftover item, so a failure
            # here never blocks the reprocess; it is logged for the operator.
            logger.error(
                "Failed to withdraw the review item before reprocess", exc_info=True
            )
            return False

    def _delete_output_data(self, input_key: str) -> None:
        """Delete previous processing output from the output bucket.

        A run from the beginning must not find OCR results a previous run left:
        the OCR function's retry-safe recovery (``discover_existing_ocr_pages``)
        would pick them up and skip OCR instead of running it with the current
        configuration.

        A broad purge: ``delete_current_output_objects`` with the default
        ``subprefixes=None`` (everything under ``<key>/`` except ``<key>/runs/``).
        The input bucket is passed so that where object keys are nested (``foo``
        reprocessed while a separate document lives at ``foo/bar.pdf``) the
        nested document's outputs, which also sit under ``foo/``, are left alone.
        """
        try:
            deleted = delete_current_output_objects(
                self._s3,
                self._output_bucket,
                input_key,
                input_bucket=self._input_bucket,
            )
            if deleted:
                logger.info(
                    "Deleted %d objects from s3://%s/%s/",
                    deleted,
                    self._output_bucket,
                    input_key,
                )
            else:
                logger.info("No previous output data found for %s", input_key)
        except Exception as error:  # noqa: BLE001
            # Non-fatal: OCR still runs but may recover stale partial data. Logged
            # at ERROR and published as a metric, so an operator can alarm on it
            # without scraping logs, as `queue_sender` does for the same symptom
            # on the ingest path. A partial purge means the run does not start
            # over cleanly: one surviving complete page is enough for OCR's
            # recovery to bring back stale text.
            logger.error(
                "Failed to delete previous output data for %s: %s", input_key, error
            )
            self._emit("StaleOutputPurgeFailed")

    def _start_over(
        self,
        object_key: str,
        existing: Any,
        pins: _Pins,
        head: Optional[Dict[str, Any]] = None,
        review_history: Sequence[Dict[str, Any]] = (),
    ) -> Document:
        """Purge the output and recreate the tracking row for a run from the start.

        ``head`` is what ``head_object`` said about the input object.
        ``review_history`` is the row's ``HITLReviewHistory``, with any entry
        this run adds: the row is written whole, and the history is the record
        of the document's reviews, so it is carried into the new row rather than
        dropped with the outputs.
        """
        if existing is not None:
            # Before the purge deletes the section results that hold them.
            self._carry_edits(
                object_key,
                [s.extraction_result_uri for s in existing.sections or []],
            )
        self._delete_output_data(object_key)

        # Caller-supplied attributes (#1851) are carried unchanged: the snapshot
        # the original intake stored on the row. Only when there is no row (it
        # expired, or the document was never ingested) are they read from the
        # object again, by the same rules intake uses.
        attribute_issues = []
        if existing is not None:
            attributes = dict(getattr(existing, "attributes", None) or {})
            # ...and so is the warning that intake dropped some, which describes
            # the same snapshot.
            attribute_issues = [
                issue
                for issue in (getattr(existing, "processing_issues", None) or [])
                if getattr(issue, "code", None)
                == document_attributes.ISSUE_ATTRIBUTES_DROPPED
            ]
        else:
            intake = document_attributes.read_object_attributes(
                (head or {}).get("Metadata") or {},
                self._input_bucket,
                self._s3,
                document_key=object_key,
            )
            attributes = intake.attributes
            if intake.dropped:
                attribute_issues.append(attributes_dropped_issue(intake.dropped))

        now = datetime.now(timezone.utc)
        current_time = now.isoformat()
        document = Document(
            id=object_key,
            input_bucket=self._input_bucket,
            input_key=object_key,
            output_bucket=self._output_bucket,
            status=Status.QUEUED,
            queued_time=current_time,
            initial_event_time=current_time,
            pages={},
            sections=[],
            config_version=pins.version,
            config_revision=pins.revision,
            config_source=pins.source,
            config_mapping_prefix=pins.mapping_prefix,
            # A Test Studio document stays one: the row is recreated, and these
            # two say which list it belongs to and which test set it is part of.
            submission_source=getattr(existing, "submission_source", None),
            test_set_id=getattr(existing, "test_set_id", None),
            attributes=attributes,
            processing_issues=attribute_issues,
        )
        expires_after = int((now + timedelta(days=self._retention_days)).timestamp())
        # Each option only when it has something to carry, so the row is written
        # as before for a document with no history and a stack with no indexed keys.
        options: Dict[str, Any] = {"expires_after": expires_after}
        if review_history:
            options["review_history"] = list(review_history)
        indexed_keys = self._indexed_attribute_keys()
        if indexed_keys:
            options["indexed_attribute_keys"] = indexed_keys
            # Same metric as intake: the row is written, and the document is
            # missing from attribute lookups until it is re-synced.
            options["on_lookup_sync_failure"] = lambda: self._emit(
                "AttributeLookupSyncFailed"
            )
        self._documents.create_document(document, **options)
        logger.info("Created fresh document object for reprocessing: %s", object_key)
        return document

    def _indexed_attribute_keys(self) -> List[str]:
        """The indexed attribute keys, or none when they cannot be read.

        Fails open, as intake does: the reprocess goes ahead, and the document's
        lookup items are re-synced by the next reprocess or a backfill.
        """
        if self._indexed_keys_loader is None:
            return []
        try:
            return list(self._indexed_keys_loader() or [])
        except Exception as e:  # noqa: BLE001 - see docstring
            logger.error(
                "Could not read the indexed attribute keys (%s)", type(e).__name__
            )
            self._emit("AttributeIndexSettingsLookupFailed")
            return []

    def _start_later(self, document: Any, answer: Eligibility, pins: _Pins) -> Any:
        """Clear the outputs of the start step and later, and update the row.

        A run a routing rule asked for that is still waiting to be queued is
        given up first, so its late event cannot take this run over. The sender
        of that run writes the row with ``requeue_for_later_start`` too, and
        needs its record until it has sent, so the record is removed here.
        """
        release_hand_off(self._documents, self._history(), document.input_key)
        return requeue_for_later_start(
            document,
            answer.start,
            sections=answer.sections,
            document_service=self._documents,
            s3=self._s3,
            input_bucket=self._input_bucket,
            output_bucket=self._output_bucket,
            # The document's own profile, or the one a later start under another
            # profile was assigned (``_pins_for``).
            version=pins.version,
            revision=pins.revision,
            source=pins.source,
            mapping_prefix=pins.mapping_prefix,
            before_delete=lambda uri: self._carry_edits(document.input_key, [uri]),
        )

    # ----- reporting ----------------------------------------------------------

    def _failed(
        self, object_key: str, start_step: str, error: Exception
    ) -> ReprocessOutcome:
        logger.error(
            "Error reprocessing document %s: %s", object_key, error, exc_info=True
        )
        # The error's own text can carry a service's message, which is not for
        # the caller; the log has it.
        message = (
            str(error)
            if isinstance(error, InputObjectMissing)
            else f"Could not queue {object_key} to run again."
        )
        return ReprocessOutcome(
            object_key=object_key,
            status=FAILED,
            start_step=start_step,
            reason=type(error).__name__,
            message=message,
        )

    def _emit(self, name: str, dimensions: Optional[Dict[str, Any]] = None) -> None:
        """Publish a count. Telemetry never affects a reprocess."""
        if self._metrics is None:
            return
        try:
            self._metrics(name, dimensions)
        except Exception as error:  # noqa: BLE001
            logger.warning("Could not publish the metric %s: %s", name, error)


def superseded_review_entry(
    record: Dict[str, Any],
    document: Any,
    *,
    actor: str,
    requested_via: str,
    run_kind: RunKind,
    start: str,
) -> Dict[str, Any]:
    """The review-history entry of a run that supersedes a finished review.

    A finished review is a legacy review completed or skipped, or a queue review
    that ended complete or rejected (``is_review_finished``), and the run
    supersedes it unless it leaves it standing (``RunPlan.reviewed``). The run is
    allowed either way; this records that it happened. The entry is in the shape
    the legacy review's own entries have (``action``, ``timestamp``, ``user``),
    which is the shape the web UI's Review Activity reads, and names who asked
    (``user``; ``requestedVia`` says how the request arrived), when, the step the
    run starts at, and the review it supersedes: its status, who finished it and,
    for a queue review, the cycle and the queue.

    ``actor``, ``requested_via`` and ``run_kind`` are the request's
    ``ReprocessOrigin`` fields. ``processChanges`` (the legacy save-and-reprocess
    resolver) records an Admin's saved edits to a finished review with this same
    entry, ``run_kind`` being ``RunKind.SAVED_EDITS``, so there is one builder of
    the entry's shape.
    """
    status = record.get("HITLStatus") or getattr(document, "hitl_status", None)
    entry: Dict[str, Any] = {
        "action": SUPERSEDED_BY_REPROCESS,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "user": actor or None,
        "requestedVia": requested_via or None,
        "runKind": run_kind.value,
        "startStep": start,
        "supersededStatus": status,
        "supersededReviewBy": (
            record.get("HITLReviewedByEmail") or record.get("HITLReviewedBy")
        ),
        "supersededCycleId": record.get("ReviewCycleId"),
        "supersededQueue": record.get("ReviewQueue"),
    }
    # Only what is known: a direct invoke names no requester, a legacy review
    # has no queue cycle.
    entry = {name: value for name, value in entry.items() if value}
    # The document history entry recording the same event has this id, so a
    # read of the review history does not show it twice.
    entry["historyId"] = hashlib.sha256(
        json.dumps(entry, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:32]
    return entry


#: ``superseded_review_entry`` fields kept in the document history entry.
_SUPERSEDED_DETAILS = {
    "startStep": "start_step",
    "runKind": "run_kind",
    "requestedVia": "requested_via",
    "supersededStatus": "superseded_status",
    "supersededReviewBy": "superseded_review_by",
    "supersededCycleId": "superseded_cycle_id",
    "supersededQueue": "superseded_queue",
}


def superseded_history_entry(object_key: str, entry: Mapping[str, Any]) -> Any:
    """The ``superseded_by_reprocess`` document history entry of a review-history
    entry ``superseded_review_entry`` built, keyed on its ``historyId``."""
    from idp_common.document_history import DocumentHistoryEntry

    at = datetime.fromisoformat(str(entry["timestamp"]))
    return DocumentHistoryEntry.new(
        object_key,
        SUPERSEDED_BY_REPROCESS,
        source="doc",
        source_id=str(entry["historyId"]),
        actor=entry.get("user") or None,
        cycle_id=entry.get("supersededCycleId") or None,
        details={
            name: entry[key]
            for key, name in _SUPERSEDED_DETAILS.items()
            if key in entry
        },
        now_ms=int(at.timestamp() * 1000),
    )


def _unresolvable_refusal(object_key: str, mapping_prefix: Optional[str]) -> str:
    """The reprocess refusal for a mapping that names a profile that does not exist.

    Names the prefix rather than the profile, as the conflict refusal does: the
    prefix is what the admin edits to fix it. A caller outside the scope of the
    mapped profile never reaches this: the resolver reports a scope denial first.
    """
    return (
        f"Refused: {object_key!r} is governed by the configuration prefix mapping "
        f"for {mapping_prefix!r}, which names a Configuration Profile that does not "
        f"exist. Recreate that profile, or change or delete the mapping, then "
        f"reprocess."
    )


def _profile_head_exists(manager: Any, profile: str) -> bool:
    """Whether a profile head item is there, without reading its body."""
    item = manager.table.get_item(
        Key={"Configuration": f"Config#{profile}"},
        ProjectionExpression="Configuration",
    ).get("Item")
    return bool(item)


# The three resolver seams, memoized for one request. A batch reprocess of N
# documents sharing one prefix would otherwise spend up to 3N DynamoDB reads whose
# answers are identical, inside API Gateway's 29s integration ceiling -- which is
# the shape that turns a constant factor into a timeout on a large batch.


def _memo_active(manager: Any, cache: Dict[Any, Any]) -> Optional[Callable[[], Any]]:
    if manager is None:
        return None

    def active() -> Any:
        if "active" not in cache:
            cache["active"] = manager.resolve_active_version()
        return cache["active"]

    return active


def _memo_published(
    manager: Any, cache: Dict[Any, Any]
) -> Optional[Callable[[str], Optional[int]]]:
    if manager is None:
        return None

    def published(profile: str) -> Optional[int]:
        key = ("published", profile)
        if key not in cache:
            cache[key] = manager.resolve_published_revision(profile)
        return cache[key]

    return published


def _memo_exists(
    manager: Any, cache: Dict[Any, Any]
) -> Optional[Callable[[str], bool]]:
    if manager is None:
        return None

    def exists(profile: str) -> bool:
        key = ("exists", profile)
        if key not in cache:
            cache[key] = _profile_head_exists(manager, profile)
        return cache[key]

    return exists
