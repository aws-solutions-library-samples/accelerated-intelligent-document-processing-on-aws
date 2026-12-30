# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Review queues resolver: queue lists, claims, drafts, dispositions, supervision.

A thin dispatcher over ``idp_common.review_queues.ReviewQueueService``. The
caller comes only from verified identity claims (``_caller_context``); no
operation accepts a user argument. Errors leave as exactly ``PermissionError``
(403), ``ValueError`` (400) or ``ResourceNotFound`` (404), because the dispatcher
maps them by class name.

A call with no identity at all is a direct Lambda invoke, gated by IAM on this
function's ARN (the SDK and the CLI). It may run the queue-definition
operations and read results and questionnaire versions, as a system Admin;
every other operation refuses it, so a direct invoke never answers a
questionnaire.
"""

import json
import logging
import os
from typing import Any, Callable

import boto3
from pydantic import ValidationError

from idp_common.api_adapter import ResourceNotFound
from idp_common.cognito_groups import groups_from_claim
from idp_common.config.configuration_manager import (
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.routing_models import RoutingConfig
from idp_common.config.routing_validation import refuse_single_outcome_shape
from idp_common.review_queues import (
    ReviewAccessDenied,
    ReviewConflict,
    ReviewItemNotFound,
    ReviewValidationError,
    routing_step,
)
from idp_common.review_queues.annotators import annotator_candidates, annotator_emails
from idp_common.review_queues.api_models import (
    ClaimNextArgs,
    CompleteArgs,
    CreateQueueArgs,
    ItemCycleArgs,
    ItemKeyArgs,
    ListAnnotatorsArgs,
    ListMyWorkArgs,
    ListQueueItemsArgs,
    ListQueuesArgs,
    MoveArgs,
    MyQueuesArgs,
    NoArgs,
    QuestionnaireVersionArgs,
    ReassignArgs,
    RejectArgs,
    ReleaseArgs,
    SaveAnswersArgs,
    SaveDraftArgs,
    SendBackArgs,
    SkipReviewArgs,
    TestRoutingArgs,
    UpdateQueueArgs,
    clamp_limit,
    summarize_validation_error,
)
from idp_common.review_queues.caller_scope import review_identity_from_claims
from idp_common.review_queues.keys import is_case_key
from idp_common.review_queues.models import CallerContext, QueueRef
from idp_common.review_queues.queue_defs import DEFAULT_QUEUE_ID, QueueDefinition
from idp_common.review_queues.service import create_review_queue_service
from idp_common.run_plan.mode import resolve_processing_mode
from idp_common.testset_scope import is_direct_invoke

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Module scope so warm invocations reuse them; the service is None when
# HITL_TABLE_NAME is unset (a wiring fault for this function).
#
# The service asks for the mode and the configuration of a profile at a revision
# when it completes a review: the processing mode of an item that records none,
# and the steps the configuration has switched on. Read when it is asked, so the
# configuration manager is built on first use.
_SERVICE = create_review_queue_service(
    configuration_of=lambda profile, revision: resolve_processing_mode(
        _configuration_manager(), profile or "default", revision
    )
)
_DYNAMODB = boto3.resource("dynamodb")
_LAMBDA = boto3.client("lambda")
_SCOPE_CACHE: dict = {}
_CONFIG_MANAGERS: dict = {}

# Annotators work the queues that list them and Reviewers every Production queue: they
# claim items (or an Admin assigns them) and work their own. Admins manage the queues
# and assign the work.
_WORKERS = frozenset({"Admin", "Annotator", "Reviewer"})
_ADMIN = frozenset({"Admin"})

#: Mirrors scripts/api_rbac_expectations.yaml.
_FIELD_GROUPS: dict[str, frozenset] = {
    "listMyReviewWork": _WORKERS,
    "getReviewItem": _WORKERS,
    "saveReviewDraft": _WORKERS,
    # The item's holder saves questionnaire answers as a draft; the service checks
    # that the caller holds the item and is a signed-in person.
    "saveReviewAnswers": _WORKERS,
    "completeReviewItem": _WORKERS,
    "rejectReviewItem": _WORKERS,
    # Home › Queues: an Annotator lists the queues that list them, a Reviewer every
    # Production queue; either opens their items, claims one (assigning it to
    # themselves) and releases it (Release). The service limits each to the queues the
    # caller works (`QueueDirectory.is_member`).
    "getMyReviewQueues": _WORKERS,
    "listReviewQueueItems": _WORKERS,
    "claimReviewItem": _WORKERS,
    "claimNextReviewItem": _WORKERS,
    "releaseReviewItem": _WORKERS,
    # The item's holder sends it back to be processed again; an Admin may for an
    # item nobody holds. The service checks which of the two the caller is.
    "sendBackReviewItem": _WORKERS,
    # What completing the item, or sending it back, will run. For the item's holder,
    # and for an Admin while the item is open or assigned: the service checks it.
    "getReviewCompletionPlan": _WORKERS,
    "renewReviewLease": _ADMIN,
    "skipReviewItem": _ADMIN,
    "getReviewQueuesOverview": _ADMIN,
    "forceReleaseReviewItem": _ADMIN,
    "reassignReviewItem": _ADMIN,
    "takeOverReviewItem": _ADMIN,
    "moveReviewItem": _ADMIN,
    "listReviewQueues": _ADMIN,
    "listAnnotators": _ADMIN,
    "createReviewQueue": _ADMIN,
    "updateReviewQueue": _ADMIN,
    "deleteReviewQueue": _ADMIN,
    "testRoutingTable": _ADMIN,
    # Results and questionnaire versions are read by integrators (the SDK and the
    # CLI, by direct invoke) and by Admins.
    "getReviewResult": _ADMIN,
    "getReviewQuestionnaire": _ADMIN,
    "listDocumentReviewResults": _ADMIN,
}

#: The operations a direct Lambda invoke (no identity) may run. The SDK and the
#: CLI administer queues through them; nothing else is offered without a caller.
_DIRECT_INVOKE_FIELDS = frozenset(
    {
        "listReviewQueues",
        "createReviewQueue",
        "updateReviewQueue",
        "deleteReviewQueue",
        # Reading results and questionnaire versions. Nothing that answers a
        # questionnaire is here: a result is accepted only from a signed-in user.
        "getReviewResult",
        "getReviewQuestionnaire",
        "listDocumentReviewResults",
    }
)

#: Who a direct invoke runs as: nobody's claims, so a fixed system Admin.
_DIRECT_INVOKE_KEY = "iam:direct-invoke"


def _groups(event: dict) -> list:
    claims = (event.get("identity") or {}).get("claims") or {}
    return groups_from_claim(claims.get("cognito:groups"))


def _caller_context(event: dict) -> CallerContext:
    """The caller, from verified claims only, with their config-version scope.

    The scope (``allowed_config_versions``) fails closed: a lookup that can't be
    evaluated refuses the request. The lookup receives the email claim as issued
    (``review_identity_from_claims``); ``email`` on the context is lowercased.
    """
    claims = (event.get("identity") or {}).get("claims") or {}
    identity = review_identity_from_claims(
        claims, surface="review-queue", dynamodb=_DYNAMODB, cache=_SCOPE_CACHE
    )
    allowed_config_versions = identity.allowed_versions
    return CallerContext(
        reviewer_key=identity.reviewer_key,
        email=identity.email,
        groups=identity.groups,
        is_admin=identity.is_admin,
        allowed_versions=allowed_config_versions,
    )


def _system_caller() -> CallerContext:
    """The caller a direct invoke runs as: an unscoped Admin with no user behind it."""
    return CallerContext(
        reviewer_key=_DIRECT_INVOKE_KEY,
        email="",
        groups=_ADMIN,
        is_admin=True,
        allowed_versions=None,
    )


def _tracking_table() -> Any:
    """The tracking table, for :func:`_refuse_withheld_document`'s reads."""
    return _DYNAMODB.Table(os.environ["TRACKING_TABLE"])


def _refuse_withheld_document(caller: CallerContext, object_key: Any) -> None:
    """Refuse a caller without Test Studio an operation on a document they are not
    shown, before the item is looked up.

    ``document_scope.refuse_withheld_document``, the rule every read of a document
    applies: a caller holding none of Admin, Author and Annotator (a Reviewer) is
    refused a Test Studio run's document and a key no document is tracked under,
    with one message, so the answer does not say whether a key names a document or
    a run's folder. Review queues are meant for production documents (routing and
    Send to review leave out any run's document, by the same module's rule). A
    caller holding Admin, Author or Annotator is answered with no read. The listing
    operations, and Claim next, name no document; the service leaves a run's items
    out of them item by item (``ReviewQueueService._test_run_item_filter``). A
    workflow case's item (``keys.is_case_key``) names no document and is not read.
    """
    if not isinstance(object_key, str) or not object_key:
        return
    if is_case_key(object_key):
        # A workflow case's item names a case step, not a document, so no tracking
        # row exists for it; the service decides who may work it.
        return
    from idp_common import document_scope

    document_scope.refuse_withheld_document(
        caller.groups, object_key, tracking_table=_tracking_table
    )


def _ref(profile, name):
    """A queue named by the call; queues are system-wide, the profile is ignored."""
    return None if not name else QueueRef(queue=name)


def _dump(model) -> Any:
    return model.model_dump(by_alias=True, mode="json")


def _my_queues(c, args):
    a = MyQueuesArgs.model_validate(args)
    return _dump(_SERVICE.get_my_queues(c, item_limit=clamp_limit(a.item_limit)))


def _list_items(c, args):
    a = ListQueueItemsArgs.model_validate(args)
    page = _SERVICE.list_queue_items(
        c,
        _ref(a.queue_profile, a.queue_name),
        claimable=a.claimable,
        limit=clamp_limit(a.limit),
        cursor=a.next_token,
    )
    return _dump(page)


def _my_work(c, args):
    a = ListMyWorkArgs.model_validate(args)
    return _dump(
        _SERVICE.list_my_work(c, limit=clamp_limit(a.limit), cursor=a.next_token)
    )


def _get_item(c, args):
    a = ItemKeyArgs.model_validate(args)
    # The service admits the item's holder and the Annotators its queue lists; for
    # anyone but the holder it is read-only (drafts and dispositions need the claim).
    detail = _SERVICE.get_item_detail(c, a.object_key)
    return _dump(detail)


def _claim(c, args):
    a = ItemCycleArgs.model_validate(args)
    return _dump(_SERVICE.claim(c, a.object_key, a.cycle_id))


def _claim_next(c, args):
    a = ClaimNextArgs.model_validate(args)
    return _dump(_SERVICE.claim_next(c, _ref(a.queue_profile, a.queue_name)))


def _renew(c, args):
    a = ItemCycleArgs.model_validate(args)
    return _dump(_SERVICE.renew(c, a.object_key, a.cycle_id))


def _release(c, args):
    a = ReleaseArgs.model_validate(args)
    return _dump(_SERVICE.release(c, a.object_key, a.cycle_id, a.reason, a.review_note))


def _save_draft(c, args):
    a = SaveDraftArgs.model_validate(args)
    return _dump(
        _SERVICE.save_draft(
            c, a.object_key, a.cycle_id, a.section_id, a.data, a.base_revision
        )
    )


def _save_answers(c, args):
    a = SaveAnswersArgs.model_validate(args)
    return _dump(
        _SERVICE.save_answers(
            c, a.object_key, a.cycle_id, a.answers, a.base_revision, a.drafts
        )
    )


def _complete(c, args):
    a = CompleteArgs.model_validate(args)
    return _dump(
        _SERVICE.complete(
            c,
            a.object_key,
            a.cycle_id,
            a.checklist,
            review_result=a.review_result,
            reason=a.reason,
            review_note=a.review_note,
            answers=a.answers,
            drafts=a.drafts,
            channel=a.channel,
        )
    )


def _get_result(c, args):
    a = ItemCycleArgs.model_validate(args)
    result = _SERVICE.get_result(c, a.object_key, a.cycle_id)
    return None if result is None else json.dumps(result, separators=(",", ":"))


def _document_results(c, args):
    a = ItemKeyArgs.model_validate(args)
    return json.dumps(_SERVICE.document_results(c, a.object_key), separators=(",", ":"))


def _get_questionnaire(c, args):
    a = QuestionnaireVersionArgs.model_validate(args)
    return _SERVICE.get_questionnaire_version(c, a.queue_id, a.version).to_json()


def _completion_plan(c, args):
    a = ItemCycleArgs.model_validate(args)
    # The service admits the item's holder, and an Admin while the item is open or
    # assigned; it decides the run as completing the item then does.
    return _dump(_SERVICE.completion_plan(c, a.object_key, a.cycle_id))


def _reject(c, args):
    a = RejectArgs.model_validate(args)
    return _dump(
        _SERVICE.reject(
            c,
            a.object_key,
            a.cycle_id,
            a.reason,
            a.review_note,
            answers=a.answers,
            drafts=a.drafts,
            channel=a.channel,
        )
    )


def _skip_review(c, args):
    """An Admin's Skip review: Skip All Reviews on one queue item."""
    a = SkipReviewArgs.model_validate(args)
    view, _sent = _SERVICE.skip_all_reviews(
        c,
        a.object_key,
        a.cycle_id,
        reason=a.reason,
        review_note=a.review_note,
        source="review_queue",
    )
    return _dump(view)


def _overview(c, args):
    NoArgs.model_validate(args)
    return _dump(_SERVICE.overview(c))


def _force_release(c, args):
    a = ItemCycleArgs.model_validate(args)
    return _dump(_SERVICE.force_release(c, a.object_key, a.cycle_id))


def _reassign(c, args):
    a = ReassignArgs.model_validate(args)
    return _dump(_SERVICE.reassign(c, a.object_key, a.cycle_id, a.assignee_email))


def _take_over(c, args):
    a = ItemCycleArgs.model_validate(args)
    return _dump(_SERVICE.take_over(c, a.object_key, a.cycle_id))


def _move(c, args):
    a = MoveArgs.model_validate(args)
    return _dump(
        _SERVICE.move(c, a.object_key, a.cycle_id, a.target_queue, a.review_note)
    )


# ------------------------------------------------- system-wide queue definitions


def _queue_view(d: QueueDefinition) -> dict:
    return {
        "id": d.id,
        "name": d.name,
        "description": d.description or None,
        "priority": d.priority,
        "checklist": list(d.checklist),
        "rejectReasons": list(d.reject_reasons),
        "releaseReasons": list(d.release_reasons),
        "acceptedReasons": [r.model_dump() for r in d.accepted_reasons],
        "reroutedReasons": [r.model_dump() for r in d.rerouted_reasons],
        "timeLimitMinutes": d.time_limit_minutes,
        "eligibleAnnotators": list(d.eligible_annotators),
        "isDefaultQueue": d.id == DEFAULT_QUEUE_ID,
        "enabled": d.enabled,
        "version": d.version,
        # null until the questionnaire is first edited; the checklist works as it
        # always did until then.
        "questionnaire": d.questionnaire.to_json() if d.questionnaire else None,
        "extractedData": d.extracted_data,
        "documentPages": d.document_pages,
    }


def _list_annotators(c, args):
    """The members of the Cognito Annotator group: who HITL work can be assigned to.
    Reviewers are never assigned work; they claim it.

    With ``items`` (the Assign dialog's selection), only the Annotators every one of
    them can be assigned to: listed on the item's queue, with a configuration scope
    that admits the item's profile. ``reassignReviewItem`` decides the same way, and
    still refuses anyone else with ``ASSIGNEE_NOT_ELIGIBLE``.
    """
    a = ListAnnotatorsArgs.model_validate(args)
    pool = os.environ.get("USER_POOL_ID", "")
    if not pool:
        raise ValueError("BAD_CONFIGURATION: USER_POOL_ID is not set")
    if a.items is None:
        return annotator_emails(pool)
    return _SERVICE.eligible_assignees(
        c,
        [(i.object_key, i.cycle_id) for i in a.items],
        annotator_candidates(pool),
    )


def _list_queues(c, args):
    a = ListQueuesArgs.model_validate(args)
    definitions, next_token = _SERVICE.list_queues(c, a)
    return {"items": [_queue_view(d) for d in definitions], "nextToken": next_token}


def _create_queue(c, args):
    a = CreateQueueArgs.model_validate(args.get("input") or {})
    return _queue_view(_SERVICE.create_queue(c, a))


def _update_queue(c, args):
    a = UpdateQueueArgs.model_validate(args.get("input") or {})
    return _queue_view(_SERVICE.update_queue(c, a))


def _delete_queue(c, args):
    """Delete a queue; its items then move to the Default queue.

    The API field is a Boolean. A direct invoke (the SDK and the CLI) is told how
    many items moved, which is what an operator deleting a queue wants to see.
    """
    queue_id = str(args.get("id") or "").strip().lower()
    if not queue_id:
        raise ValueError("BAD_ARGUMENT: id is required")
    moved = _SERVICE.delete_queue(c, queue_id)
    return moved if c.reviewer_key == _DIRECT_INVOKE_KEY else True


# ------------------------------------------------------------------- send back


def _send_back(c, args):
    """Send a document in review back to be processed again.

    The service says whether this caller may (the item's holder, or an Admin).
    The run is then asked of the reprocess function, which withdraws the review
    and queues the document. It is invoked with no identity: this function has
    authorised the reviewer, who need not be allowed to reprocess documents.

    The call names no step. The reprocess service starts a sent-back run at
    classification (the beginning in Blueprint mode).
    """
    a = SendBackArgs.model_validate(args)
    item = _SERVICE.authorize_send_back(c, a.object_key, a.cycle_id)
    payload = {
        "info": {"fieldName": "reprocessDocument"},
        "arguments": {
            "objectKeys": [a.object_key],
            "origin": {
                "kind": "sent_back",
                "actor": c.email,
                "cycleId": item.cycle_id,
                # The reprocess payload's key keeps its name (the run's origin
                # note); the API argument is reviewNote.
                "note": a.review_note or "",
            },
        },
    }
    response = _LAMBDA.invoke(
        FunctionName=os.environ["REPROCESS_FUNCTION_NAME"],
        InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    body = json.loads(response["Payload"].read() or b"null")
    if response.get("FunctionError"):
        detail = body if isinstance(body, dict) else {}
        logger.error(
            "The reprocess function failed for a send-back: %s",
            detail.get("errorType", "error"),
        )
        raise RuntimeError("The document could not be sent back")
    results = body.get("results") if isinstance(body, dict) else None
    for result in results or []:
        if isinstance(result, dict) and result.get("objectKey") == a.object_key:
            return result
    logger.error("The reprocess function returned no result for a send-back")
    raise RuntimeError("The document could not be sent back")


# --------------------------------------------------------------- test a table


def _configuration_manager() -> ConfigurationManager:
    """A ConfigurationManager over this deployment's table, kept per container."""
    table_name = os.environ["CONFIGURATION_TABLE_NAME"]
    if table_name not in _CONFIG_MANAGERS:
        _CONFIG_MANAGERS[table_name] = ConfigurationManager(table_name=table_name)
    return _CONFIG_MANAGERS[table_name]


def _routing_argument(raw: Any) -> RoutingConfig | None:
    """The routing section to try: ``None`` when the call sends none.

    A section written with the single outcome is refused, as a save refuses it:
    the models drop that key, so the table would be tested as "no review".
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError("BAD_ARGUMENT: routing is not valid JSON") from None
    if not isinstance(raw, dict):
        raise ValueError("BAD_ARGUMENT: routing must be an object")
    try:
        refuse_single_outcome_shape(raw)
    except ConfigurationValidationError as e:
        raise ValueError(f"INVALID_ROUTING: {e}") from None
    return RoutingConfig.model_validate(raw)


def _test_routing(c, args):
    """What a routing table decides for a processed document. Changes nothing."""
    a = TestRoutingArgs.model_validate(args)
    routing = _routing_argument(a.routing)
    document = _SERVICE.document_service.get_document(a.object_key)
    if document is None:
        raise ResourceNotFound(f"NOT_FOUND: no document '{a.object_key}'")
    # The configuration at the revision the document is pinned to, and the mode
    # it selects.
    resolved = resolve_processing_mode(
        _configuration_manager(),
        getattr(document, "config_version", None) or "default",
        getattr(document, "config_revision", None),
    )
    if resolved.config is None:
        raise ResourceNotFound(
            "NOT_FOUND: the document's configuration could not be read"
        )
    try:
        result = routing_step.test_table(
            document,
            resolved.config,
            routing,
            mode=resolved.mode,
            store=_SERVICE.store,
        )
    except ConfigurationValidationError as e:
        raise ValueError(f"INVALID_ROUTING: {e}") from None
    return _dump(result)


_FIELDS: dict[str, Callable[[CallerContext, dict], Any]] = {
    "getMyReviewQueues": _my_queues,
    "listReviewQueueItems": _list_items,
    "listMyReviewWork": _my_work,
    "getReviewItem": _get_item,
    "claimReviewItem": _claim,
    "claimNextReviewItem": _claim_next,
    "renewReviewLease": _renew,
    "releaseReviewItem": _release,
    "sendBackReviewItem": _send_back,
    "saveReviewDraft": _save_draft,
    "saveReviewAnswers": _save_answers,
    "completeReviewItem": _complete,
    "getReviewCompletionPlan": _completion_plan,
    "rejectReviewItem": _reject,
    "skipReviewItem": _skip_review,
    "getReviewQueuesOverview": _overview,
    "forceReleaseReviewItem": _force_release,
    "reassignReviewItem": _reassign,
    "takeOverReviewItem": _take_over,
    "moveReviewItem": _move,
    "listReviewQueues": _list_queues,
    "listAnnotators": _list_annotators,
    "createReviewQueue": _create_queue,
    "updateReviewQueue": _update_queue,
    "deleteReviewQueue": _delete_queue,
    "testRoutingTable": _test_routing,
    "getReviewResult": _get_result,
    "getReviewQuestionnaire": _get_questionnaire,
    "listDocumentReviewResults": _document_results,
}


def handler(event, context):
    field = (event.get("info") or {}).get("fieldName", "")
    args = event.get("arguments") or {}
    # Field and argument keys only: never identity, claims, notes or draft data.
    logger.info("Review queues resolver field=%s argKeys=%s", field, sorted(args))
    fn = _FIELDS.get(field)
    if fn is None:
        raise ValueError("BAD_ARGUMENT: unsupported field")
    # An event with no identity is a direct Lambda invoke, admitted by IAM on this
    # function's ARN. The REST route cannot produce that shape: the dispatcher
    # rebuilds ``identity`` from the authorizer's verified claims. It runs the
    # queue-definition operations only; for any other field it has no caller to
    # act as, and is refused by the group check like a caller in no group.
    direct = is_direct_invoke(event) and field in _DIRECT_INVOKE_FIELDS
    if not direct and not _FIELD_GROUPS[field].intersection(_groups(event)):
        logger.warning("Rejecting review-queue request field=%s code=ROLE", field)
        raise PermissionError(
            "ROLE: this operation requires one of "
            + ", ".join(sorted(_FIELD_GROUPS[field]))
        )
    if _SERVICE is None:
        raise RuntimeError("Review queues are not configured")
    caller = _system_caller() if direct else _caller_context(event)
    _refuse_withheld_document(caller, args.get("objectKey"))
    try:
        return fn(caller, args)
    except ValidationError as e:
        raise ValueError("BAD_ARGUMENT: " + summarize_validation_error(e)) from None
    except ReviewAccessDenied as e:
        logger.warning("Rejecting review-queue request field=%s code=%s", field, e.code)
        raise PermissionError(str(e)) from None
    except (ReviewConflict, ReviewValidationError) as e:
        logger.info("Refused review-queue request field=%s code=%s", field, e.code)
        raise ValueError(str(e)) from None
    except ReviewItemNotFound as e:
        raise ResourceNotFound(str(e)) from None
