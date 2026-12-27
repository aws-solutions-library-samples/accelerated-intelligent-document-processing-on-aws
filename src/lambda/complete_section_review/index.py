# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Lambda function to complete HITL section review."""

import hashlib
import json
import logging
import os
from datetime import datetime, timezone

import boto3

from idp_common import document_scope
from idp_common.cognito_groups import groups_from_claim
from idp_common.docs_service import create_document_service
from idp_common.dynamodb.service import REVIEW_RESULTS_ATTRIBUTE
from idp_common.models import Status
from idp_common.review_queues import legacy_skip
from idp_common.review_queues.statuses import (
    FINISHED_HITL_STATUSES,
    QUEUE_MANAGED_MESSAGE,
    SKIP_ALL_REASONS,
    LegacyHitlStatus,
    is_review_finished,
    is_review_raised,
)
from idp_common.review_queues.testset_docs import (
    TestSetDocStore,
    store_assigned_count,
)
from idp_common.review_queues.testset_summaries import summarize_document
from idp_common.run_plan.models import RunKind, RunPlan
from idp_common.run_plan.sender import EVENT_DOCUMENT_RUN_REQUESTED, send_run
from idp_common.stored_pages import append_review_history_entries, expand_stored_item
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

dynamodb = boto3.resource("dynamodb")
s3_client = boto3.client("s3")
sqs_client = boto3.client("sqs")

TRACKING_TABLE_NAME = os.environ.get("TRACKING_TABLE_NAME", "")
HITL_TABLE_NAME = os.environ.get("HITL_TABLE_NAME", "")
OUTPUT_BUCKET = os.environ.get("OUTPUT_BUCKET", "")
TEST_SET_BUCKET = os.environ.get("TEST_SET_BUCKET", "")
#: Longest skip note kept, the review queues' note limit.
MAX_SKIP_NOTE = 1000
# Per-container cache of callers' configuration scopes (see config_scope).
_user_scope_cache: dict = {}
#: ``_editHistory`` entries of a legacy section review's saves carry this source.
SECTION_REVIEW_EDIT_SOURCE = "section-review"

# The document history (idp_common.document_history), built on first use: None
# when neither DOCUMENT_HISTORY_TABLE nor TRACKING_TABLE is set, and nothing is
# recorded.
_HISTORY_STORE_CACHE: dict = {}


def _history_store():
    if "store" not in _HISTORY_STORE_CACHE:
        from idp_common.document_history import history_store_from_env

        _HISTORY_STORE_CACHE["store"] = history_store_from_env()
    return _HISTORY_STORE_CACHE["store"]


def handler(event, context):
    """Handle section review completion from the REST dispatcher."""
    logger.info(f"Received event: {json.dumps(sanitize_event_for_logging(event))}")

    field_name = event.get("info", {}).get("fieldName", "")
    arguments = event.get("arguments", {})
    object_key = arguments.get("objectKey")
    section_id = arguments.get("sectionId")
    edited_data = arguments.get("editedData")

    # Extract user identity from the dispatcher's resolver event
    identity = event.get("identity", {})
    username = identity.get("username", "")
    user_email = identity.get("claims", {}).get("email", "")
    user_groups = groups_from_claim(identity.get("claims", {}).get("cognito:groups"))
    is_admin = "Admin" in user_groups

    # RBAC: HITL review operations are Admin+Reviewer, plus Annotator for test-set
    # ground-truth annotation. Schema directives carry no enforcement weight on
    # this API; the dispatcher's manifest and this check are the controls, so a
    # Viewer/Author can never reach these operations.
    #
    # Annotator group membership only reaches the operation; _assert_annotator_scope
    # then narrows it to documents in the caller's allowedTestSets. A Reviewer-only
    # caller is kept to production documents, and refused a key no document is
    # tracked under, by _refuse_withheld_document below.
    if not ({"Admin", "Reviewer", "Annotator"}.intersection(user_groups)):
        logger.warning(
            f"Forbidden: caller {user_email} (groups={user_groups}) "
            f"attempted HITL operation '{field_name}'"
        )
        raise PermissionError(
            "Unauthorized: review operations require Admin, Reviewer or Annotator group"
        )

    # Production HITL work is confined to the caller's configuration scope, the
    # same axis every document read applies. Checked before anything else about
    # the document is consulted, so an out-of-scope key learns nothing further.
    if object_key:
        _assert_configuration_scope(event, object_key, user_groups)

    # A Reviewer works production review only, and is not shown a Test Studio
    # run's document or told whether a key names a document; refused before the
    # queue guard, whose distinct refusal would otherwise say the document exists.
    if object_key:
        _refuse_withheld_document(user_groups, object_key)

    # Documents in a review queue are worked only through the review-queue
    # operations (leases, dispositions), for every caller (D30).
    if object_key:
        _assert_not_queue_managed(object_key)

    if field_name == "claimReview":
        if not object_key:
            raise ValueError("objectKey is required")
        _assert_annotator_scope(event, user_groups, object_key, user_email)
        return claim_review(object_key, username, user_email)

    if field_name == "releaseReview":
        if not object_key:
            raise ValueError("objectKey is required")
        _assert_annotator_scope(event, user_groups, object_key, user_email)
        return release_review(object_key, username, user_email, is_admin)

    if field_name == "skipAllSectionsReview":
        # Not available to Annotator: skipping marks a document reviewed without
        # looking at it, which is the set owner's decision.
        is_reviewer = "Reviewer" in user_groups
        if not is_admin and not is_reviewer:
            logger.warning(
                f"Forbidden: caller {user_email} attempted skipAllSectionsReview"
            )
            raise PermissionError(
                "Only administrators and reviewers can skip sections review"
            )
        if not object_key:
            raise ValueError("objectKey is required")
        reason = arguments.get("reason")
        if reason not in SKIP_ALL_REASONS:
            raise ValueError(
                "reason is required and must be one of: " + ", ".join(SKIP_ALL_REASONS)
            )
        note = (arguments.get("note") or "").strip()[:MAX_SKIP_NOTE] or None
        resubmit = arguments.get("resubmit")
        if resubmit is None:
            resubmit = True
        elif not isinstance(resubmit, bool):
            raise ValueError("resubmit must be a boolean")
        _assert_annotator_scope(event, user_groups, object_key, user_email)
        return skip_all_sections_review(
            object_key,
            username,
            user_email,
            reason,
            note,
            is_admin=is_admin,
            resubmit=resubmit,
        )

    if field_name == "saveSectionReviewEdits":
        # Not available to Annotator, whose Test Studio saves complete the section
        # by design (completeSectionReview).
        if not is_admin and "Reviewer" not in user_groups:
            logger.warning(
                f"Forbidden: caller {user_email} attempted saveSectionReviewEdits"
            )
            raise PermissionError(
                "Only administrators and reviewers can save review edits"
            )
        if not object_key or not section_id:
            raise ValueError("objectKey and sectionId are required")
        if not edited_data:
            raise ValueError("editedData is required")
        _assert_annotator_scope(event, user_groups, object_key, user_email)
        return save_section_review_edits(
            object_key, section_id, edited_data, username, is_admin
        )

    if not object_key or not section_id:
        raise ValueError("objectKey and sectionId are required")

    _assert_annotator_scope(event, user_groups, object_key, user_email)
    _assert_test_set_assignee(event, object_key, user_email)
    _assert_production_review_open(object_key, username, is_admin)
    result = complete_section_review(
        object_key, section_id, edited_data, username, user_email
    )
    _finish_test_set_task(object_key, user_email)
    return result


def _test_set_of(object_key):
    """``(test_set_id, filename)`` of a Test Studio review document, else None."""
    table = dynamodb.Table(TRACKING_TABLE_NAME)
    doc = table.get_item(Key={"PK": f"doc#{object_key}", "SK": "none"}).get("Item", {})
    test_set_id = doc.get("TestSetId")
    if not test_set_id:
        return None, None, doc
    filename = object_key.split("/", 1)[1] if "/" in object_key else object_key
    return test_set_id, filename, doc


def _doc_store():
    return TestSetDocStore(dynamodb.Table(HITL_TABLE_NAME))


def _finish_test_set_task(object_key, user_email):
    """Refresh the document's queue summary after a section review.

    Its reviewed-section count shows the work in progress on HITL › Queue
    Management; once every section is reviewed the assignment ends and the document
    leaves the Annotator's Home › Tasks. Best-effort: the review itself succeeded.
    """
    try:
        test_set_id, filename, _ = _test_set_of(object_key)
        if not test_set_id or not TEST_SET_BUCKET or not HITL_TABLE_NAME:
            return
        summary = summarize_document(s3_client, TEST_SET_BUCKET, test_set_id, filename)
        store = _doc_store()
        store.upsert_summary(test_set_id, summary)
        if summary.get("labelSource") == "reviewed-human":
            store.mark_reviewed(test_set_id, filename)
            logger.info(f"Task complete: {test_set_id}/{filename} by {user_email}")
        store_assigned_count(dynamodb.Table(TRACKING_TABLE_NAME), store, test_set_id)
    except Exception as e:  # noqa: BLE001 — the review itself succeeded
        logger.info(f"Queue summary of {object_key} not refreshed after review: {e}")


def _assert_test_set_assignee(event, object_key, user_email):
    """An Annotator saves a Test Studio document only when it is assigned to them.

    Admins and Authors assign the work and are not held to it. Documents outside a
    test set are unaffected. Refusals leave as ``ValueError`` (400).
    """
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    if {"Admin", "Author"} & set(groups):
        return
    test_set_id, filename, _ = _test_set_of(object_key)
    if not test_set_id:
        return
    try:
        _doc_store().assert_assignee(test_set_id, filename, user_email)
    except ValueError as e:
        logger.warning(f"Rejecting save of {object_key}: {e}")
        raise ValueError(str(e)) from None


def _assert_configuration_scope(event, object_key, user_groups):
    """Refuse a production document outside the caller's configuration scope.

    A Reviewer scoped to one profile (under strict tenant isolation, to one tenant)
    must not claim, edit, skip or complete another profile's review. Applies to
    production documents only: a Test Studio document (one carrying a
    ``TestSetId``) is governed by the Annotator's ``allowedTestSets`` scope in
    :func:`_assert_annotator_scope`, unchanged here. Admins skip the lookup.

    A key with no tracked document is refused for a scoped caller, with the same
    message as an out-of-scope one.
    """
    if "Admin" in user_groups:
        return
    doc = (
        dynamodb.Table(TRACKING_TABLE_NAME)
        .get_item(Key={"PK": f"doc#{object_key}", "SK": "none"})
        .get("Item")
    )
    if doc and doc.get("TestSetId"):
        return
    scope = document_scope.resolve_caller_scope(
        document_scope.caller_claims(event),
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=dynamodb,
        cache=_user_scope_cache,
    )
    version = document_scope.config_version_of_item(doc)
    document_scope.assert_document_in_scope(
        object_key, scope, config_version_of=lambda _key: version
    )


def _refuse_withheld_document(groups, object_key):
    """Refuse a caller without Test Studio a document they are not shown.

    ``document_scope.refuse_withheld_document``, the rule every read of a document
    applies: a caller holding none of Admin, Author and Annotator (here, a
    Reviewer) is refused a document a Test Studio run submitted (``TestSetId``,
    ``SubmissionSource`` or the run's folder) and a key no document is tracked
    under, with one message and as ``ResourceAccessDenied``, so the answer does not
    say whether a key names a document or a run's folder. Test-set documents are
    worked by Annotators. A caller holding one of those groups is not read.
    """
    document_scope.refuse_withheld_document(
        groups,
        object_key,
        tracking_table=lambda: dynamodb.Table(TRACKING_TABLE_NAME),
    )


def _assert_annotator_scope(event, groups, object_key, email):
    """Verify the caller may work this document, given its test set (if any).

    The document's tracking item is read once, and only for a caller who is scoped:

    * A scoped Annotator: a review document carries its originating ``TestSetId``,
      which is checked against the caller's allowedTestSets. A document with no test
      set is production HITL work and is refused.
    * A Reviewer who is not also Admin, Author or Annotator is not read here: the
      handler has already refused such a caller a Test Studio run's document, and a
      key no document is tracked under (:func:`_refuse_withheld_document`).

    Only Admin and Author are exempt — the same set ``testset_scope`` treats as
    unscoped. Exempting Reviewer as well turned object scope *off* for anyone holding
    both Reviewer and Annotator instead of intersecting the two, so the two
    enforcement layers disagreed: the library refuses such a caller, this Lambda
    waved them through. Since annotators are assigned by hand in Cognito (there is no
    external-IdP mapping for the role), holding both is an easy mistake to make.
    """
    if {"Admin", "Author"}.intersection(groups):
        return
    if "Annotator" not in groups:
        return

    test_set_id, _filename, _doc = _test_set_of(object_key)

    from idp_common.testset_scope import (
        TestSetAccessDenied,
        assert_can_access_test_set,
    )

    if not test_set_id:
        logger.warning(
            f"Forbidden: annotator attempted review of non-test-set document "
            f"{object_key}"
        )
        raise PermissionError(
            "Unauthorized: annotators may only review test-set documents"
        )
    try:
        assert_can_access_test_set(event, test_set_id)
    except TestSetAccessDenied as e:
        # An authorization refusal: the dispatcher maps PermissionError to 403.
        raise PermissionError(str(e)) from None


def _assert_production_review_open(object_key, username, is_admin):
    """Hold completeSectionReview on a production document to its siblings' rules.

    A finished review is closed: ``claimReview``, ``releaseReview`` and
    ``saveSectionReviewEdits`` refuse it, and completing it again would overwrite the
    section's reviewed result and re-stamp the document as reviewed by the caller. So
    it is refused here too (``REVIEW_FINISHED``), for every role. And, as for
    ``saveSectionReviewEdits``, only the review's owner or an Admin completes it.

    Test Studio documents are not held to either rule. Their review copy is how a
    reviewed label is corrected into the set's next version, which happens after
    the review finished by design; the set's assignee rule
    (``_assert_test_set_assignee``) governs who saves, and every correction is
    recorded in the label's ``_editHistory``.
    """
    doc = _read_review_row(object_key)
    if not doc:
        # No such document: complete_section_review reports it as not found, as
        # saveSectionReviewEdits does, rather than as an ownership refusal.
        return
    if doc.get("TestSetId"):
        return
    if _review_finished(doc.get("HITLStatus")):
        logger.warning(f"Rejecting completion of the finished review of {object_key}")
        raise _review_finished_error("complete")
    if not is_admin and doc.get("HITLReviewOwner", "") != username:
        logger.warning(
            f"Denied: completion of the review of {object_key} by a non-owner"
        )
        raise PermissionError(
            "Only the review owner or an admin can complete a review; start the "
            "review first"
        )


def _assert_not_queue_managed(object_key):
    """Refuse a document whose review is managed by a review queue (D30)."""
    from idp_common.review_queues.statuses import normalize_hitl_status

    table = dynamodb.Table(TRACKING_TABLE_NAME)
    doc = (
        table.get_item(
            Key={"PK": f"doc#{object_key}", "SK": "none"},
            ProjectionExpression="HITLStatus",
        ).get("Item")
        or {}
    )
    if normalize_hitl_status(doc.get("HITLStatus")).queue_managed:
        logger.warning("Rejecting legacy review operation on a queue-managed document")
        raise ValueError(QUEUE_MANAGED_MESSAGE)


#: The shared review vocabulary (``idp_common.review_queues.statuses`` and
#: ``legacy_skip``), under the names this module and its tests use.
_review_finished = is_review_finished
_review_raised = is_review_raised
_not_finished_condition = legacy_skip.not_finished_condition
_review_raised_condition = legacy_skip.review_raised_condition
_review_finished_error = legacy_skip.review_finished_error
_no_review_pending_error = legacy_skip.no_review_pending_error
_skip_all_offered = legacy_skip.skip_offered
_UI_SKIP_HIDDEN_STATUSES = legacy_skip.UI_SKIP_HIDDEN_STATUSES


def _finished_hitl_statuses():
    """Every stored ``HITLStatus`` value :func:`_review_finished` accepts."""
    return FINISHED_HITL_STATUSES


def _read_review_row(object_key):
    """The tracking row, read consistently so a review finished a moment ago shows."""
    return legacy_skip.read_review_row(dynamodb.Table(TRACKING_TABLE_NAME), object_key)


def _save_section_edits(document, object_key, section_id, edited_data, actor=""):
    """Write a section's edited result JSON to its output URI, or raise.

    The server builds the result's ``_editHistory``: the stored list (the edited
    data's own list is not kept) plus one entry for the changes, which is also
    recorded as a ``field_edited`` entry in the document's history.
    """
    section = next((s for s in document.sections if s.section_id == section_id), None)
    if section is None:
        raise ValueError(
            f"Cannot save edited data: section '{section_id}' not found in "
            f"document '{object_key}'"
        )
    if not section.extraction_result_uri:
        raise ValueError(
            f"Cannot save edited data: section '{section_id}' in document "
            f"'{object_key}' has no output URI to write to"
        )
    from idp_common.document_history.field_edits import entry_to_history, server_edit

    data = json.loads(edited_data) if isinstance(edited_data, str) else edited_data
    if not isinstance(data, dict):
        raise ValueError("editedData must be a JSON object")
    stored, tag = _read_section_result(section.extraction_result_uri)
    saved, entry = server_edit(
        stored,
        data,
        edited_by=actor or "unknown",
        section_id=str(section_id),
        base_tag=str(tag),
        source=SECTION_REVIEW_EDIT_SOURCE,
    )
    save_edited_data_to_s3(section.extraction_result_uri, saved)
    store = _history_store()
    if entry is not None and store is not None:
        store.record(entry_to_history(object_key, str(section_id), entry))


def save_section_review_edits(
    object_key, section_id, edited_data, username="", is_admin=False
):
    """Save a reviewer's edits to a section without completing its review.

    The review stays In Progress with its owner; it completes only through
    processChanges or skipAllSectionsReview. Only the review owner, or an Admin,
    may save, and not once the review has finished.
    """
    document_service = create_document_service(mode="dynamodb")
    document = document_service.get_document(object_key)
    if not document:
        raise ValueError(f"Document {object_key} not found")

    table = dynamodb.Table(TRACKING_TABLE_NAME)
    doc = (
        table.get_item(
            Key={"PK": f"doc#{object_key}", "SK": "none"},
            ProjectionExpression="HITLStatus, HITLReviewOwner",
        ).get("Item")
        or {}
    )
    # Queue statuses never reach here (_assert_not_queue_managed).
    if _review_finished(doc.get("HITLStatus")):
        logger.warning(
            f"Rejecting save of review edits on finished review {object_key}"
        )
        raise ValueError("This review is already finished; its edits are closed")
    if not is_admin and doc.get("HITLReviewOwner", "") != username:
        logger.warning(f"Denied: save of review edits on {object_key} by a non-owner")
        raise PermissionError(
            "Only the review owner or an admin can save edits; start the review first"
        )

    _save_section_edits(document, object_key, section_id, edited_data, username)
    logger.info(
        f"Saved review edits for section {section_id} of {object_key} by {username}"
    )
    return build_document_response(object_key)


def complete_section_review(
    object_key, section_id, edited_data=None, username="", user_email=""
):
    """Mark a section as review complete and update document status."""
    logger.info(
        f"Completing review for section {section_id} of document {object_key} by user {username}"
    )

    # Load document using document service
    document_service = create_document_service(mode="dynamodb")
    document = document_service.get_document(object_key)

    if not document:
        raise ValueError(f"Document {object_key} not found")

    # If the caller supplied edited data, we MUST be able to persist it. Fail
    # loudly instead of marking the section reviewed with the edits silently
    # dropped (which would return success while losing the reviewer's work).
    if edited_data:
        _save_section_edits(
            document, object_key, section_id, edited_data, user_email or username
        )
        write_correction_to_test_set_baseline(
            object_key, section_id, edited_data, username, user_email
        )
    else:
        # Confirming labels unchanged is still a review: it is a human asserting
        # the extraction is correct, which is exactly what a golden dataset
        # records. Without this the baseline kept its draft-machine tag, so the
        # test set showed "Awaiting review" after every document had been
        # confirmed, a later labeling run could overwrite the confirmation, and
        # the confidence curve never learned that those fields were right.
        confirm_test_set_baseline_reviewed(object_key, section_id, username, user_email)

    # Get current pending and completed sections from document model
    pending = set(document.hitl_sections_pending or [])
    completed = set(document.hitl_sections_completed or [])

    # Get skipped from DynamoDB (not in document model)
    table = dynamodb.Table(TRACKING_TABLE_NAME)
    response = table.get_item(Key={"PK": f"doc#{object_key}", "SK": "none"})
    doc = response.get("Item", {})
    skipped = set(doc.get("HITLSectionsSkipped", []) or [])

    # If HITLSectionsPending was never initialized, initialize it from all sections.
    # Every section starts pending, including the one being reviewed now: the move to
    # completed just below is the single place a section leaves the pending set, on
    # this path and on the one where the set came from the stored item.
    if not pending and not completed and not skipped:
        pending = {
            section.section_id for section in document.sections if section.section_id
        }
        logger.info(f"Initialized HITLSectionsPending from sections: {pending}")

    # Move section from pending to completed
    if section_id in pending:
        pending.remove(section_id)
    completed.add(section_id)

    # Check if all sections are reviewed (completed or skipped)
    all_completed = len(pending) == 0
    has_skipped = len(skipped) > 0

    # Determine new Review Status
    if all_completed:
        new_hitl_status = (
            LegacyHitlStatus.SKIPPED.value
            if has_skipped
            else LegacyHitlStatus.COMPLETED.value
        )
    else:
        new_hitl_status = LegacyHitlStatus.IN_PROGRESS.value

    # Update document model with Review Status
    document.hitl_status = new_hitl_status
    document.hitl_sections_pending = list(pending)
    document.hitl_sections_completed = list(completed)

    # Update via document service
    document_service.update_document(document)
    logger.info(
        f"Updated HITLStatus to '{new_hitl_status}' for document {object_key}. "
        f"Pending: {list(pending)}, Completed: {list(completed)}, All done: {all_completed}"
    )

    # Update review-specific fields in DynamoDB (not in document model)
    review_record = {
        "sectionId": section_id,
        "reviewedBy": username or "unknown",
        "reviewedByEmail": user_email or "",
        "reviewedAt": datetime.now(timezone.utc).isoformat(),
    }
    # The document history entry recording the same event has this id, so a read
    # of the review history does not show it twice.
    review_record["historyId"] = hashlib.sha256(
        json.dumps([object_key, review_record], sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]
    # Appended by DynamoDB rather than by this process, so a second annotator
    # finishing another section in the same window cannot overwrite this record.
    # Reading the array, appending in Python and writing the whole array back is
    # a lost update: both writers succeed, and the loser's entry is gone with
    # nothing reporting it. `list_append` is the right remedy here rather than a
    # version check because the attribute is append-only and order-insensitive —
    # no writer needs to see another's entry, so there is no conflict to detect
    # and no retry to get wrong. `if_not_exists` covers the first entry on a
    # document that has never been reviewed, where the attribute is absent.
    update_expr = (
        "SET HITLReviewHistory = "
        "list_append(if_not_exists(HITLReviewHistory, :empty_history), :new_history)"
    )
    expr_values = {":empty_history": [], ":new_history": [review_record]}

    if all_completed:
        # Record who finished the review, as skipAllSectionsReview and
        # processChanges do; without it "Review Completed By" reads blank.
        update_expr += (
            ", HITLCompleted = :hitlCompleted, HITLReviewedBy = :reviewedBy, "
            "HITLReviewedByEmail = :reviewedByEmail"
        )
        expr_values[":hitlCompleted"] = True
        expr_values[":reviewedBy"] = username or "unknown"
        expr_values[":reviewedByEmail"] = user_email or ""
        update_expr += " REMOVE HITLPendingReview"

    # The history is folded after the append when it no longer fits the item,
    # and an append the item has no room for is retried after folding, so a
    # long-reviewed document does not lose this review (idp_common.stored_pages).
    append_review_history_entries(
        table,
        {
            "Key": {"PK": f"doc#{object_key}", "SK": "none"},
            "UpdateExpression": update_expr,
            "ExpressionAttributeValues": expr_values,
        },
    )

    logger.info(
        f"Section {section_id} marked complete. Remaining: {len(pending)}. All done: {all_completed}"
    )
    _record_section_reviewed(object_key, review_record, all_completed)

    # If all sections are completed, trigger reprocessing for summarization/evaluation
    if all_completed:
        trigger_reprocessing(object_key)

    # Return document data
    return build_document_response(object_key)


def _read_section_result(s3_uri):
    """The stored section result and a tag naming it (its ETag); ``({}, "none")``
    when there is none yet."""
    from idp_common.document_history.field_edits import sha256_hex
    from idp_common.utils import parse_s3_uri

    bucket, key = parse_s3_uri(s3_uri)
    try:
        response = s3_client.get_object(Bucket=bucket, Key=key)
    except s3_client.exceptions.NoSuchKey:
        return {}, "none"
    body = response["Body"].read()
    return json.loads(body), response.get("ETag") or sha256_hex(body)


def _record_section_reviewed(object_key, review_record, all_completed):
    """Record ``section_reviewed`` in the document history, keyed on the review
    history record's ``historyId``. Best-effort, after the review is written."""
    store = _history_store()
    if store is None:
        return
    from idp_common.document_history import DocumentHistoryEntry

    at = datetime.fromisoformat(review_record["reviewedAt"])
    store.record(
        DocumentHistoryEntry.new(
            object_key,
            "section_reviewed",
            source="doc",
            source_id=review_record["historyId"],
            actor=review_record.get("reviewedByEmail")
            or review_record.get("reviewedBy"),
            details={
                "section_id": review_record["sectionId"],
                "review_completed": bool(all_completed),
            },
            now_ms=int(at.timestamp() * 1000),
        )
    )


def save_edited_data_to_s3(s3_uri, edited_data):
    """Save edited JSON data back to S3."""
    try:
        # Parse S3 URI: s3://bucket/key
        if not s3_uri.startswith("s3://"):
            logger.error(f"Invalid S3 URI: {s3_uri}")
            return

        parts = s3_uri[5:].split("/", 1)
        if len(parts) != 2:
            logger.error(f"Invalid S3 URI format: {s3_uri}")
            return

        bucket = parts[0]
        key = parts[1]

        # Parse edited_data if it's a string
        if isinstance(edited_data, str):
            data = json.loads(edited_data)
        else:
            data = edited_data

        # UI sends full JSON structure (with inference_result, explainability_info, etc.)
        # Save it directly - no transformation needed
        s3_client.put_object(
            Bucket=bucket,
            Key=key,
            Body=json.dumps(data, indent=2),
            ContentType="application/json",
        )
        logger.info(f"Saved edited data to {s3_uri}")

    except Exception as e:
        logger.error(f"Failed to save edited data to S3: {str(e)}")
        raise


_test_set_labels = None


def _labels():
    """The one Test Studio label writer, built once per container."""
    global _test_set_labels
    if _test_set_labels is None:
        from idp_common.review_queues.testset_labels import TestSetLabels

        _test_set_labels = TestSetLabels(
            s3_client,
            TEST_SET_BUCKET,
            doc_table=dynamodb.Table(HITL_TABLE_NAME) if HITL_TABLE_NAME else None,
            curve_table=dynamodb.Table(TRACKING_TABLE_NAME),
        )
    return _test_set_labels


def _test_set_document(object_key):
    """``(table, tracking row, test set id, filename)`` for a test-set review document,
    or None for any other document.

    A test-set review document is keyed ``{test_run_id}/{filename}`` and carries
    ``TestSetId``; its labels are the set's baseline for ``filename``.
    """
    table = dynamodb.Table(TRACKING_TABLE_NAME)
    doc = table.get_item(Key={"PK": f"doc#{object_key}", "SK": "none"}).get("Item", {})
    test_set_id = doc.get("TestSetId")
    if not test_set_id:
        return None
    filename = object_key.split("/", 1)[1] if "/" in object_key else object_key
    return table, doc, test_set_id, filename


def write_correction_to_test_set_baseline(
    object_key, section_id, edited_data, username="", user_email=""
):
    """Persist a HITL correction to the owning test set's baseline (ground truth).

    Writing to the set's baseline, and not only to the document's own output, is what
    makes a review reusable as versionable ground truth. The label is written by
    ``idp_common.review_queues.testset_labels`` (reviewed provenance, the edit
    history, the curve observations, the section's draft deleted). Best-effort: a
    document outside a test set, or a failed write, must not fail the review.
    """
    if not TEST_SET_BUCKET:
        return
    try:
        found = _test_set_document(object_key)
        if not found:
            return  # Not a test-set review document — nothing to do.
        table, doc, test_set_id, filename = found
        data = json.loads(edited_data) if isinstance(edited_data, str) else edited_data
        if not isinstance(data, dict):
            logger.warning(f"Ignoring a non-object correction for {object_key}")
            return
        from idp_common.review_queues.testset_labels import LabelEditor

        written = _labels().write_reviewed(
            test_set_id,
            filename,
            section_id,
            data,
            editor=LabelEditor(name=username or "unknown", email=user_email or ""),
            source="annotation-review",
            require_existing=False,
            skip_if_reviewed=False,
        )
        if written and not written.was_reviewed:
            count_document_if_fully_reviewed(
                table, test_set_id, filename, section_id, doc.get("Sections") or []
            )
    except Exception as e:  # noqa: BLE001 — best-effort; must not break the review
        logger.error(
            f"Failed to write correction to test-set baseline for {object_key}: {e}"
        )


def count_document_if_fully_reviewed(
    table, test_set_id, filename, section_id, sections
):
    """Add one to the set's reviewed-document count when this was its last section.

    A document counts as reviewed only when every section is, so the other
    sections' baselines are checked (none for a single-section document). The
    count exists only once getAnnotationQueue has stored a full one, so the update
    is conditional on it. Best-effort.
    """
    others = [
        str(s.get("Id"))
        for s in sections
        if isinstance(s, dict)
        and s.get("Id") is not None
        and str(s.get("Id")) != str(section_id)
    ]
    for other in others:
        label = _read_json(
            TEST_SET_BUCKET,
            f"{test_set_id}/baseline/{filename}/sections/{other}/result.json",
        )
        if not isinstance(label, dict) or label.get("labelSource") != "reviewed-human":
            return
    try:
        table.update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression="ADD QueueReviewedDocs :one SET QueueCountsAt = :at",
            ConditionExpression="attribute_exists(QueueReviewedDocs)",
            ExpressionAttributeValues={
                ":one": 1,
                ":at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            },
        )
    except Exception as e:  # noqa: BLE001 — no stored count yet, or a transient fault
        logger.info(f"Reviewed count for test set {test_set_id} not updated: {e}")


def confirm_test_set_baseline_reviewed(
    object_key, section_id, username="", user_email=""
):
    """Tag a baseline human-reviewed when the reviewer changed nothing.

    "The labels are correct" is a verdict, not the absence of one: every field keeps
    its predicted value, and a human has asserted those values are right. The label
    is rewritten as reviewed, with a revision entry and the curve observations that
    all say "the model was correct". An already reviewed label is left alone.

    Best-effort, and a no-op outside a test set or when no baseline exists yet.
    """
    if not TEST_SET_BUCKET:
        return
    try:
        found = _test_set_document(object_key)
        if not found:
            return
        table, doc, test_set_id, filename = found
        from idp_common.review_queues.testset_labels import LabelEditor

        written = _labels().write_reviewed(
            test_set_id,
            filename,
            section_id,
            None,
            editor=LabelEditor(name=username or "unknown", email=user_email or ""),
            source="annotation-review",
            require_existing=False,
            skip_if_reviewed=True,
        )
        if written and not written.was_reviewed:
            count_document_if_fully_reviewed(
                table, test_set_id, filename, section_id, doc.get("Sections") or []
            )
    except Exception as e:  # noqa: BLE001 — must not break the review
        logger.error(f"Failed to confirm test-set baseline for {object_key}: {e}")


def _read_json(bucket, key):
    """Read a JSON object from S3, or None if absent/unreadable."""
    try:
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
        return json.loads(body)
    except Exception:  # noqa: BLE001 — absence is normal (first review of a doc)
        return None


def trigger_reprocessing(object_key):
    """Trigger reprocessing via SQS queue after HITL completion.

    Sends the document to the queue with a ``legacy_review`` run plan, which
    starts at the beginning: the workflow runs with intelligent skip logic
    (OCR/Classification/Extraction/Assessment are skipped since data exists), and
    only Summarization and Evaluation re-run.
    """
    try:
        # Load document from DynamoDB
        dynamodb_service = create_document_service(mode="dynamodb")
        document = dynamodb_service.get_document(object_key)

        if not document:
            logger.error(f"Document {object_key} not found for reprocessing")
            return

        # Set bucket names from environment
        document.input_bucket = os.environ.get("INPUT_BUCKET")
        document.output_bucket = os.environ.get("OUTPUT_BUCKET")

        # Reset status for reprocessing
        document.status = Status.QUEUED
        document.start_time = None
        document.completion_time = None
        document.workflow_execution_arn = None
        # The run starts from the beginning: a new processing, so the review
        # results of the last one are no longer the document's (#1980).
        if getattr(document, "review_results", None):
            document.review_results = []
            dynamodb_service.remove_attributes(object_key, [REVIEW_RESULTS_ATTRIBUTE])

        queue_url = os.environ.get("QUEUE_URL")
        if queue_url:
            # Stored in the working bucket when there is one, with a reference in
            # the message: a full document can exceed the queue's message size.
            send_run(
                sqs_client,
                queue_url,
                document=document,
                plan=RunPlan(kind=RunKind.LEGACY_REVIEW, start="beginning"),
                event_type=EVENT_DOCUMENT_RUN_REQUESTED,
                working_bucket=os.environ.get("WORKING_BUCKET") or None,
                prefix="hitl_complete",
            )
            logger.info(
                f"Queued document {object_key} for reprocessing after HITL completion"
            )
        else:
            logger.warning("QUEUE_URL not configured, skipping reprocessing trigger")

    except Exception as e:
        logger.error(f"Failed to trigger reprocessing for {object_key}: {str(e)}")
        _put_resubmit_failure_metric()


def _put_resubmit_failure_metric():
    """Count a failed resubmit (``ReviewResubmitFailures``); never raises."""
    try:
        from idp_common.metrics import put_metric

        put_metric("ReviewResubmitFailures", 1)
    except Exception:  # noqa: BLE001 — a metric must not fail the review
        logger.debug("ReviewResubmitFailures not published", exc_info=True)


def skip_all_sections_review(
    object_key,
    username="",
    user_email="",
    reason=None,
    note=None,
    is_admin=False,
    resubmit=True,
):
    """Skip all pending section reviews and mark the document complete.

    ``reason`` and ``note`` say why nobody checked it, and are kept with the skip in
    ``HITLReviewHistory``. A caller who is not an Admin may skip only where the web
    UI offers Skip All Reviews: a review was raised and has not finished. The skip
    itself is :func:`idp_common.review_queues.legacy_skip.skip_legacy_review`.
    """
    logger.info(f"Skipping all sections review for document {object_key} by {username}")

    legacy_skip.skip_legacy_review(
        dynamodb.Table(TRACKING_TABLE_NAME),
        lambda key: create_document_service(mode="dynamodb").get_document(key),
        object_key,
        username=username,
        user_email=user_email,
        reason=reason,
        note=note,
        require_offered=not is_admin,
        source="ui",
        resubmitted=resubmit,
    )

    # Skipping all reviews resolves every pending section, so the document is now
    # fully reviewed, exactly like completing the final section via
    # complete_section_review (which calls trigger_reprocessing on all_completed).
    # With ``resubmit`` (the default) the same downstream reprocessing runs here:
    # Summarization/Evaluation re-run with the existing (unedited) data and, on
    # workflow success, the Step Functions "SUCCEEDED" event drives the optional
    # post-processing Lambda hook. The caller may opt out (Skip All Reviews dialog:
    # "Resubmit for downstream processing").
    if resubmit:
        trigger_reprocessing(object_key)

    return build_document_response(object_key)


def claim_review(object_key, username="", user_email=""):
    """Claim a document for review (assigns reviewer as owner)."""
    logger.info(f"Claiming review for document {object_key} by {username}")

    # Load document using document service to verify it exists
    document_service = create_document_service(mode="dynamodb")
    document = document_service.get_document(object_key)

    if not document:
        raise ValueError(f"Document {object_key} not found")

    # A finished review stays finished: claiming it would set it back to In
    # Progress and reopen its edits. Read consistently, so a review finished a
    # moment ago is refused; the write's condition below holds the same rule at the
    # moment of the write.
    #
    # Claiming also needs a review to have been raised, or it would write Review In
    # Progress onto a document nobody routed for review and list it as one. This is
    # the rule the web UI offers Start Review by, and it holds for every caller,
    # Admins included, like the finished check. The write's condition holds it too.
    row = _read_review_row(object_key)
    if _review_finished(row.get("HITLStatus")):
        logger.warning(f"Rejecting claim of finished review {object_key}")
        raise _review_finished_error("start")
    if not _review_raised(row):
        logger.warning(f"Rejecting claim of {object_key}: no review was raised")
        raise _no_review_pending_error("start")

    table = dynamodb.Table(TRACKING_TABLE_NAME)
    not_finished, finished_values = _not_finished_condition()
    raised, raised_values = _review_raised_condition()

    # Conditional, so the claim is exclusive rather than advisory, and the condition
    # is the *only* ownership test here. A read-then-check before this write cannot
    # be one: two annotators clicking Claim at the same moment both pass it and both
    # write, and the collaborative queue is exactly the feature that depends on only
    # one winning. It also cannot refuse anything this condition accepts, since it
    # answers from an eventually consistent read — a document released a moment ago
    # can still read as owned, and refusing that claim is wrong. So ownership is
    # decided once, here, and the recovery path below phrases the refusal. Updating
    # in place (rather than via the document model) also avoids re-serializing
    # metering data.
    try:
        table.update_item(
            Key={"PK": f"doc#{object_key}", "SK": "none"},
            UpdateExpression="SET HITLStatus = :status, HITLReviewOwner = :owner, HITLReviewOwnerEmail = :email",
            ConditionExpression=(
                "(attribute_not_exists(HITLReviewOwner) OR HITLReviewOwner = :owner "
                f"OR HITLReviewOwner = :empty) AND {not_finished} AND {raised}"
            ),
            ExpressionAttributeValues={
                ":status": LegacyHitlStatus.IN_PROGRESS.value,
                ":owner": username,
                ":email": user_email,
                ":empty": "",
                **finished_values,
                **raised_values,
            },
        )
    except dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
        # Lost the race. Re-read so the message names the actual winner, and keep the
        # "already claimed" phrasing — the UI matches on it to skip to the next
        # document instead of dead-ending. Read consistently, so a review that
        # finished in the race is reported as finished rather than as claimed by its
        # owner. A winner with no recorded name is reported as "another reviewer",
        # which keeps the phrase the UI keys on.
        current = (
            table.get_item(
                Key={"PK": f"doc#{object_key}", "SK": "none"}, ConsistentRead=True
            ).get("Item")
            or {}
        )
        if _review_finished(current.get("HITLStatus")):
            logger.warning(
                f"Rejecting claim of a review finished during it {object_key}"
            )
            raise _review_finished_error("start") from None
        if not _review_raised(current):
            logger.warning(f"Rejecting claim of {object_key}: no review is raised now")
            raise _no_review_pending_error("start") from None
        winner = current.get("HITLReviewOwner") or "another reviewer"
        logger.info(f"Claim race lost on {object_key}: already claimed by {winner}")
        raise ValueError(f"Document is already claimed by {winner}") from None

    logger.info(
        f"Review claimed for document {object_key} by {username}, HITLStatus set to InProgress"
    )
    return build_document_response(object_key)


def release_review(object_key, username="", user_email="", is_admin=False):
    """Release a document review (removes owner assignment)."""
    logger.info(f"Releasing review for document {object_key} by {username}")

    # Load document using document service to verify it exists
    document_service = create_document_service(mode="dynamodb")
    document = document_service.get_document(object_key)

    if not document:
        raise ValueError(f"Document {object_key} not found")

    table = dynamodb.Table(TRACKING_TABLE_NAME)
    # Consistent, so a release straight after a claim sees the claim's owner.
    response = table.get_item(
        Key={"PK": f"doc#{object_key}", "SK": "none"}, ConsistentRead=True
    )
    doc = response.get("Item", {})
    current_owner = doc.get("HITLReviewOwner", "")

    # Releasing gives up a claim, and writes Review Pending, which lists the
    # document for every Reviewer. With no claim there is nothing to give up, and
    # the row may be one no review was raised on or a finished review the list
    # recognises only by its status; the web UI's bulk Release sends every selected
    # row. So an unclaimed document is refused rather than put in every Reviewer's
    # queue.
    if not current_owner:
        logger.warning("Rejecting release of a document nobody has claimed")
        raise ValueError(
            "NOT_CLAIMED: nobody has claimed this review, so there is nothing to release"
        )

    # A finished review keeps its owner (the reviewer who finished it), so the
    # NOT_CLAIMED check above admits it; releasing it would write Review Pending and
    # put a finished review back in every Reviewer's queue. Refused for every caller,
    # as the web UI offers Release on no finished review.
    if _review_finished(doc.get("HITLStatus")):
        logger.warning(f"Rejecting release of finished review {object_key}")
        raise _review_finished_error("release")

    if not is_admin and current_owner and current_owner != username:
        logger.warning("Forbidden: release of a review owned by another user")
        raise PermissionError(
            "Only the review owner or an admin can release this review"
        )

    # Update Review Status and remove review owner directly in DynamoDB
    # This avoids re-serializing metering data which could cause issues
    not_finished, finished_values = _not_finished_condition()
    try:
        table.update_item(
            Key={"PK": f"doc#{object_key}", "SK": "none"},
            UpdateExpression="SET HITLStatus = :status, HITLPendingReview = :pending REMOVE HITLReviewOwner, HITLReviewOwnerEmail",
            ConditionExpression=not_finished,
            ExpressionAttributeValues={
                ":status": LegacyHitlStatus.REVIEW_PENDING.value,
                ":pending": "true",
                **finished_values,
            },
        )
    except dynamodb.meta.client.exceptions.ConditionalCheckFailedException:
        logger.warning(f"Rejecting release of a review finished during it {object_key}")
        raise _review_finished_error("release") from None

    logger.info(
        f"Review released for document {object_key}, HITLStatus set to Review Pending"
    )
    return build_document_response(object_key)


def _convert_decimals(obj):
    """Recursively convert Decimal values to int/float for JSON serialization."""
    from decimal import Decimal

    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    elif isinstance(obj, dict):
        return {k: _convert_decimals(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [_convert_decimals(i) for i in obj]
    elif isinstance(obj, set):
        return [_convert_decimals(i) for i in obj]
    return obj


def build_document_response(object_key):
    """Build standard document response."""
    table = dynamodb.Table(TRACKING_TABLE_NAME)
    response = table.get_item(Key={"PK": f"doc#{object_key}", "SK": "none"})
    # A long document's page list (#2439) and review history may be stored
    # compressed; the response carries them as ``Pages`` and ``HITLReviewHistory``.
    doc = expand_stored_item(response.get("Item", {}))

    # Convert all Decimal values for JSON serialization
    doc = _convert_decimals(doc)

    result = {
        "ObjectKey": object_key,
        "ObjectStatus": doc.get("ObjectStatus", ""),
        "InitialEventTime": doc.get("InitialEventTime", ""),
        "QueuedTime": doc.get("QueuedTime", ""),
        "WorkflowStartTime": doc.get("WorkflowStartTime", ""),
        "CompletionTime": doc.get("CompletionTime", ""),
        "WorkflowExecutionArn": doc.get("WorkflowExecutionArn", ""),
        "WorkflowStatus": doc.get("WorkflowStatus", ""),
        "PageCount": doc.get("PageCount", 0),
        "Sections": doc.get("Sections", []),
        "Pages": doc.get("Pages", []),
        "Metering": doc.get("Metering", ""),
        "EvaluationReportUri": doc.get("EvaluationReportUri", ""),
        "EvaluationStatus": doc.get("EvaluationStatus", ""),
        "SummaryReportUri": doc.get("SummaryReportUri", ""),
        "HITLStatus": doc.get("HITLStatus", ""),
        "HITLTriggered": doc.get("HITLTriggered", False),
        "HITLCompleted": doc.get("HITLCompleted", False),
        "HITLReviewURL": doc.get("HITLReviewURL", ""),
        "HITLSectionsPending": doc.get("HITLSectionsPending", []),
        "HITLSectionsCompleted": doc.get("HITLSectionsCompleted", []),
        "HITLSectionsSkipped": doc.get("HITLSectionsSkipped", []),
        "HITLReviewOwner": doc.get("HITLReviewOwner", ""),
        "HITLReviewOwnerEmail": doc.get("HITLReviewOwnerEmail", ""),
        "HITLReviewedBy": doc.get("HITLReviewedBy", ""),
        "HITLReviewedByEmail": doc.get("HITLReviewedByEmail", ""),
        "HITLReviewHistory": doc.get("HITLReviewHistory", []),
        "TraceId": doc.get("TraceId", ""),
    }
    # Final safety conversion to ensure no Decimals slip through
    return _convert_decimals(result)
