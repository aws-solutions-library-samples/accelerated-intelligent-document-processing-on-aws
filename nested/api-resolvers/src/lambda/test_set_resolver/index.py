import concurrent.futures
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from idp_common import page_tokens, s3_targets  # type: ignore
from idp_common.api_adapter import (  # type: ignore
    ReportedServerError,
    ResourceAccessDenied,
    ResourceNotFound,
    caller_safe_error_summary,
)
from idp_common.api_arguments import (  # type: ignore
    PAGE_CURSOR_REFUSAL,
    require_choice,
)
from idp_common.cognito_groups import groups_from_claim
from idp_common.config_scope import (  # type: ignore
    SCOPE_KEY_CLAIM,
    SCOPE_SUB_CLAIM,
    ScopeLookupError,
    caller_email_from_claims,
    caller_sub_from_claims,
    resolve_allowed_config_versions,
    scope_allows,
    user_row_key,
)
from idp_common.document_versions import (  # type: ignore
    is_own_output,
    nested_document_keys,
)
from idp_common.dynamodb import DynamoDBClient  # type: ignore
from idp_common.dynamodb.client import (  # type: ignore
    DynamoDBError,
    DynamoDBUnprocessedKeysError,
)
from idp_common.evaluation.confidence_curve import (  # type: ignore
    DEFAULT_FIELDS_PER_DOC,
    DEFAULT_PAGES_PER_DOC,
    estimate_for_target,
)
from idp_common.evaluation.curve_store import CurveStore  # type: ignore
from idp_common.forced_sections import (  # type: ignore
    ForcedSectionsError,
    encode_forced_sections,
)
from idp_common.models import Status  # type: ignore
from idp_common.review_queues import testset_summaries  # type: ignore
from idp_common.review_queues.annotators import (  # type: ignore
    ANNOTATOR_GROUP,
    COGNITO_SOURCE,
    cognito_account,
    persona_for_groups,
)
from idp_common.review_queues.exceptions import (  # type: ignore
    ReviewConflict,
    ReviewItemNotFound,
    ReviewValidationError,
)
from idp_common.review_queues.queue_defs import DEFAULT_RELEASE_REASONS  # type: ignore
from idp_common.review_queues.statuses import LEGACY_DONE  # type: ignore
from idp_common.review_queues.testset_docs import (  # type: ignore
    SUMMARY_BUILDING,
    SUMMARY_READY,
    SUMMARY_VERSION,
    TestSetDocStore,
    notify_assigned,
    notify_unassigned,
    request_summaries,
    store_assigned_count,
    time_limit_minutes,
    validate_time_limit,
)
from idp_common.review_queues.testset_labels import (  # type: ignore
    EXTRACTED_AS_CLASS_KEY,
    MAX_SECTION_LABEL_BYTES,
    DraftMove,
    LabelEditor,
    SectionDraft,
    TestSetLabels,
    append_edit_history,
)
from idp_common.review_queues.testset_summaries import (  # type: ignore
    LABEL_SOURCE_DRAFT,
    LABEL_SOURCE_HUMAN,
    attach_label_metadata,
    list_baseline_sections,
    summarize_document,
)
from idp_common.s3 import find_matching_files, parse_modified_after  # type: ignore
from idp_common.testset_label_jobs import (  # type: ignore
    drafting_run_ids,
    legacy_drafting_run,
    oldest_first,
)
from idp_common.testset_scope import (  # type: ignore
    TestSetAccessDenied,
    assert_can_access_test_set,
    caller_email,
    clear_scope_cache,
)
from idp_common.user_scope import find_user_row  # type: ignore

# Constants
MAX_ZIP_SIZE_BYTES = 1073741824  # 1 GB

logger = logging.getLogger()

# The label-metadata helpers live in idp_common.review_queues.testset_summaries;
# their resolver-module names stay importable.
_absent_field_paths = testset_summaries.absent_field_paths
_alert_counts = testset_summaries.alert_counts
_confidence_threshold = testset_summaries.confidence_threshold
_min_confidence = testset_summaries.min_confidence
_walk_confidence_named = testset_summaries.walk_confidence_named
list_child_path = testset_summaries.list_child_path
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def validate_test_set_name(name):
    """Validate test set name: alphanumeric, spaces, hyphens, underscores only, max 50 chars

    ``fullmatch`` rather than ``match`` with ``$``, which also matches before a trailing
    newline, and a literal space rather than ``\\s``, which admits tabs, newlines and
    Unicode spaces such as U+00A0.
    """
    if not name or not isinstance(name, str):
        return False
    return bool(re.fullmatch(r"[a-zA-Z0-9 _-]+", name)) and len(name) <= 50


# Document class names come from a config's `classes`. All 120 shipped across
# config_library use letters, digits, spaces, hyphens and underscores and nothing
# else ("Bank Statement", "Bank-Statement", "PA-Claims-Evidence", "BANK_CHECK"),
# so the character set is exactly that — no dot and no slash, which a first draft
# allowed and which let "../../etc/passwd" through.
#
# A literal space rather than `\s`, which admits newlines and tabs. And matched with
# `fullmatch`, not `match`: `$` matches BEFORE a trailing newline, so
# "Bank Statement\n" passes `^...$` even with the space literal. A test caught that
# after this comment had already claimed otherwise.
#
# ASCII-only matters concretely: the value is carried as S3 object *user metadata*,
# where a non-ASCII class name surfaced as a botocore failure and a 500 rather
# than a clean rejection.
_DOCUMENT_CLASS_RE = re.compile(r"[a-zA-Z0-9 _-]+")
_DOCUMENT_CLASS_MAX_LEN = 100
# A baseline section id, which becomes part of an S3 key: the ids the pipeline and
# update_test_set_document_sections write are short decimal strings.
_SECTION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def validate_document_class(document_class):
    """Validate a caller-supplied document class before it reaches S3 metadata.

    ``reextractTestSetDocument`` is reachable by the **Annotator** group, the
    lowest-privilege role, and its ``documentClass`` flows reviewer → resolver →
    ``generate_draft_labels`` → SQS → S3 user metadata → ``Document.from_s3_event``
    → a forced class and a forced section. Nothing along that path constrained it,
    and the dispatcher deliberately does not deep-validate nested input fields.

    This bounds the shape only. It does NOT check membership of the deployment's
    configured classes, although this Lambda can read the configuration table (for
    the label schema check, ``_refuse_labels_that_break_schema``): which profile's
    classes a re-extract is held to is a separate decision. A well-formed but
    unconfigured class therefore still yields a section with no schema and so no
    extracted fields — visibly wrong in the UI rather than silently wrong. Worth
    closing separately.
    """
    if document_class is None or document_class == "":
        return True  # Optional: absence means "leave the class alone".
    if not isinstance(document_class, str):
        return False
    if len(document_class) > _DOCUMENT_CLASS_MAX_LEN:
        return False
    return bool(_DOCUMENT_CLASS_RE.fullmatch(document_class))


def validate_description(description):
    """Validate description: max 500 chars only"""
    if description is None or description == "":
        return True  # Optional field
    if not isinstance(description, str):
        return False
    return len(description) <= 500


# Two S3 clients, deliberately. They differ only in endpoint, and conflating
# them is what made Test Studio return an opaque 504 in private deployments.
#
# S3_ENDPOINT_URL (set only when S3PresignedUrlViaVpcEndpoint=true or a BYO
# endpoint override is configured) is the *S3 interface VPC endpoint* hostname.
# Its purpose is the URL string handed to the BROWSER: presigning is an offline
# signing operation, so a Lambda can mint a VPCE-hosted URL from anywhere.
#
# Data-plane calls are the opposite. This function is NOT VPC-attached (see the
# cfn_nag/checkov notes on TestSetResolverFunction in the nested template), and
# a VPCE hostname resolves to the endpoint's PRIVATE addresses. Sending LIST /
# GET / PUT there from outside the VPC does not fail — it hangs until the
# connect timeout, and since REST API Gateway abandons an integration at 29s the
# browser only ever sees `504`, with nothing in the resolver log to explain it.
# getTestSets is where this bites first: it lists the whole test-set bucket plus
# ~4 more calls per prefix on every poll.
#
# So: presign with the endpoint, talk to S3 without it. The regular client also
# matches what the rest of the codebase already does from these Lambdas
# (idp_common.s3 builds a plain client), which is why only the calls made
# through this module were affected.
_s3_endpoint_url = os.environ.get("S3_ENDPOINT_URL") or None
_s3_addressing = "virtual" if _s3_endpoint_url else "path"

# Browser-facing presigned POST/GET URLs only.
s3_presign_config = Config(
    signature_version="s3v4",
    s3={"addressing_style": _s3_addressing},
)
s3_presign_client = boto3.client(
    "s3", endpoint_url=_s3_endpoint_url, config=s3_presign_config
)

# Bounds for the data-plane client, applied ONLY where there is private-network
# S3 configuration to get wrong. That is the whole failure this guards: an
# endpoint or route that cannot be reached, which stalls instead of erroring and
# gets turned into a bodiless 504 by the 29s API Gateway ceiling. A public
# deployment has no endpoint and no route to misconfigure, so it keeps botocore's
# stock timeouts and this change is a no-op there rather than a new way to fail.
#
# botocore reads max_attempts as a RETRY count, so this is 2 total attempts:
# worst case 2 x (3s connect + 8s read) = 22s for a SINGLE call, plus standard-mode
# backoff sleeps (rand(0,1) x min(2^i, 20)s), which are not in that 22s. This does
# NOT bound the operation: getTestSets lists the bucket and makes ~4 more calls per
# prefix, so a whole-operation bound would have to be a multiple of this. It is a
# per-call guard against an unreachable endpoint stalling indefinitely, not a proof
# the operation fits the 29s budget — that is the dispatcher's read bound
# (_RESOLVER_READ_TIMEOUT_SECONDS), which returns a labelled 504 regardless of how
# many calls this resolver makes. One retry is kept for genuinely transient S3
# errors (503 SlowDown). read_timeout is per socket read rather than per operation,
# so 8s of silence mid-transfer is far outside normal for the small LIST/GET
# responses this resolver makes — S3 answers these in tens of milliseconds.
_S3_DATAPLANE_BOUNDS = (
    {
        "connect_timeout": 3,
        "read_timeout": 8,
        "retries": {"mode": "standard", "max_attempts": 1},
    }
    if _s3_endpoint_url
    else {}
)

# Every actual S3 API call this resolver makes.
# Fan-out for the baseline snapshot, and the ceiling it can reach inside one request.
_SNAPSHOT_CONCURRENCY = 16
# The ceiling is set by the **dispatcher's** budget, not the function's Timeout: the
# dispatcher bounds its invoke at _RESOLVER_READ_TIMEOUT_SECONDS = 20 (see
# http_api_dispatcher) so that it, rather than API Gateway's 29s clock, loses the race and
# can return a labelled 504. Past 20s the caller has already been told the request failed
# while this function keeps working — and publishing, unlike opening a draft, then leaves a
# version behind that the caller does not know exists. (``clientToken`` is what stops the
# retry that follows from creating a second one; the ceiling is what keeps the window rare.)
#
# Derived, not measured: at 16-way fan-out and a pessimistic 50ms per server-side copy,
# N objects take N/16 x 0.05s, so 3000 is ~9.4s. The rest of the 20s absorbs a cold start,
# the LIST pagination, the reservation, the version write and the pointer writes.
#
# What that arithmetic omits is the cost most likely to bind, and the reason the figure stays
# unverified: at MemorySize 1024 this function has about 0.6 vCPU, and sixteen Python
# threads share one GIL, so 3000 SigV4 signings and response parses are **client-side CPU**
# rather than network latency the fan-out can hide. Measure before raising it. If a real set
# needs more, the lever is memory — which buys CPU — or the asynchronous snapshot the refusal
# message names, not a larger ceiling here.
#
# Note also that the refusal happens after the version number is reserved, so every attempt
# on an oversize set spends a number. Harmless — gaps are by design — but visible.
_SNAPSHOT_MAX_OBJECTS = 3000

s3_config = Config(
    signature_version="s3v4",
    s3={"addressing_style": "path"},
    # Several 16-worker pools share this client — the snapshot copy, the label harvest, the
    # per-version snapshot probes — and the default pool of 10 would log "Connection pool is
    # full" and serialize the rest.
    max_pool_connections=_SNAPSHOT_CONCURRENCY,
    **_S3_DATAPLANE_BOUNDS,
)
s3_client = boto3.client("s3", config=s3_config)
db_client = DynamoDBClient(table_name=os.environ["TRACKING_TABLE"])


def _caller_in_groups(event, allowed):
    """Defense-in-depth RBAC check against the caller's Cognito groups.

    The schema restricts these fields via @aws_cognito_user_pools(cognito_groups),
    but we also enforce the group server-side so the operation is never reachable
    by an unauthorized caller even if the schema directive is missing or
    misconfigured (e.g. the prior @aws_auth directive, which AppSync silently
    ignores on a multi-auth API).
    """
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    return bool(set(allowed).intersection(groups))


def _assert_set_access(event, test_set_id):
    """`assert_can_access_test_set` for this caller and test set."""
    assert_can_access_test_set(event, test_set_id)


# Operations a scoped Annotator may reach; every other field here is test-set
# management and stays Admin/Author. Each of these must also enforce per-set scope
# via assert_can_access_test_set — reaching the operation is not the same as being
# allowed to see a given set.
ANNOTATOR_ALLOWED_FIELDS = (
    "getAnnotationQueue",
    # Saving an assigned document that has no review copy (authored ground truth);
    # the handler requires the caller to be its assignee.
    "saveTestSetDocumentSection",
    # Saving an assigned document's section edits as a draft, which is not reviewed
    # and starts nothing; the handler requires the caller to be its assignee.
    "saveTestSetDocumentSectionDraft",
    # Handing an assigned document back to its queue (Release); the handler
    # requires the caller to be its assignee.
    "releaseTestSetDocument",
    "getTestSetDocuments",
    "reextractTestSetDocument",
    # The workspace shows annotators what their review is buying (accuracy now vs
    # after, evidence count, quality tier). Without this the call 403s on every
    # annotator page load and the panel is silently absent for the role it exists
    # for. Per-set scope is still asserted in the handler below.
    "estimateReviewEffort",
    # Starting a re-extract without being able to watch it is not a capability. The
    # editor kicks off reextractTestSetDocument (allowed above) and then polls this
    # for the outcome, so leaving it off the list meant an annotator's class
    # correction ran to completion server-side while the UI reported
    # "Could not re-extract this document" — a failure message over a job that
    # worked. Per-set scope is asserted in the handler below, as for the others.
    "getDraftLabelJob",
    # Correcting a wrong packet split is annotation work, exactly as correcting a wrong
    # class is — and it is the correction most often needed in practice. Per-set scope
    # asserted in the dispatch below.
    "updateTestSetDocumentSections",
    # Opening the version transition annotating commits to. An annotator is the role that
    # begins an annotation session, so refusing this would make the queue unusable for
    # them — and it is the operation that preserves the labels being edited away from.
    # Per-set scope asserted in the dispatch below.
    "openTestSetAnnotationDraft",
    # The documents assigned to the caller, across sets (Home › Tasks). An
    # assignment can outlive the caller's scope, so the handler drops every set
    # assert_can_access_test_set refuses.
    "listMyTestSetTasks",
)

# Fields narrower than the Admin/Author default. Resetting discards every label in
# a set including human-reviewed ones, so an Author who can otherwise manage test
# sets cannot destroy the team's annotation work. Importing by file pattern is
# Admin-only because matching keys is a search over the whole bucket: an Author
# probing patterns would learn which documents exist, including ones the
# document list hides from a profile-scoped account, and an import copies them
# with their baselines. Authors still create sets from a zip, by generation, or
# empty.
ADMIN_ONLY_FIELDS = (
    # Admins assign test-set documents to any listed Annotator.
    "assignTestSetDocuments",
    "unassignTestSetDocuments",
    # HITL › Queue Management's Test Studio queue settings (Admin-only page).
    "updateTestSetQueue",
    "resetTestSetLabels",
    "listBucketFiles",
    "addTestSet",
    "addDocumentsToTestSet",
)


# The per-document saves that write one test-set document's ground truth (its field
# values, its class or its page grouping) or the label's provenance, each of which
# also holds the caller to the document's assignee. A document with a review copy is
# completed by Admins and Annotators, so every one of these applies the same rule to
# an Author (`_assert_author_may_edit`), and the rule is about the document rather
# than about one operation. A new per-document save belongs here; the resolver tests
# assert each branch listed here calls the check. One other operation applies the
# check without being listed, because it is not a per-document save:
# `generateDraftLabels` with a forced `documentClass`, which is the re-extract after a
# class correction, checks its one named document in its dispatch branch.
GROUND_TRUTH_WRITE_FIELDS = (
    "saveTestSetDocumentSection",
    "saveTestSetDocumentSectionDraft",
    "updateTestSetDocumentSections",
    "reextractTestSetDocument",
)


# Inputs only an Admin may send to an operation an Author may otherwise call, by
# operation. Each writes a setting an ADMIN_ONLY_FIELDS operation owns:
# `claimLeaseMinutes` on updateTestSet is the reminder time limit that
# updateTestSetQueue (HITL › Queue Management's queue settings) writes as
# `timeLimitMinutes`. A non-Admin request that sends one, with any value but null,
# is refused whole, before anything is written. An operation that gains an input
# writing an Admin-only setting belongs here.
ADMIN_ONLY_INPUTS = {
    "updateTestSet": ("claimLeaseMinutes",),
}


def _admin_only_inputs_sent(field_name, arguments):
    """The ADMIN_ONLY_INPUTS of ``field_name`` this request sends, in order."""
    names = ADMIN_ONLY_INPUTS.get(field_name, ())
    if not names:
        return []
    arguments = arguments or {}
    nested = arguments.get("input")
    sources = [arguments] + ([nested] if isinstance(nested, dict) else [])
    return [
        name
        for name in names
        if any(source.get(name) is not None for source in sources)
    ]


# Admin and Annotator, not Author: the Test Studio queues (Admins see every set, an
# Annotator only the sets whose queue lists them: Home › Queues).
ADMIN_AND_ANNOTATOR_FIELDS = ("listTestSetQueues",)

# Annotator only: an Annotator listed on a set's queue claims one of its documents,
# which assigns it to them. Admins assign (assignTestSetDocuments) rather than claim.
ANNOTATOR_ONLY_FIELDS = ("claimTestSetDocument",)

#: Operations slower than this are logged at WARNING, so slow pages can be traced.
SLOW_OP_MS = 3000


def handler(event, context):
    started = time.monotonic()
    field_name = (event.get("info") or {}).get("fieldName")
    try:
        return _dispatch(event, context)
    finally:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if elapsed_ms > SLOW_OP_MS:
            logger.warning(f"event=slow_test_set_op field={field_name} ms={elapsed_ms}")


def _dispatch(event, context):
    field_name = event["info"]["fieldName"]
    logger.info(f"Test set resolver invoked with field_name: {field_name}")

    # Defense-in-depth: test-set operations are Admin+Author, plus the
    # ANNOTATOR_ALLOWED_FIELDS allowlist; ADMIN_ONLY_FIELDS, ADMIN_AND_ANNOTATOR_FIELDS
    # and ANNOTATOR_ONLY_FIELDS narrow or replace that default.
    # Allow direct Lambda invocations (no 'identity' field or identity=None) for CI/automation.
    # AppSync invocations always have 'identity' with non-None value, so RBAC is still enforced for UI users.
    # Security: Direct invocation path is gated by IAM (lambda:InvokeFunction permission on this ARN),
    # not Cognito groups. CI/automation uses IAM credentials; UI users go through AppSync + Cognito.
    is_appsync_invoke = event.get("identity") is not None
    if is_appsync_invoke:
        if field_name in ADMIN_ONLY_FIELDS:
            allowed_groups = ["Admin"]
        elif field_name in ADMIN_AND_ANNOTATOR_FIELDS:
            allowed_groups = ["Admin", "Annotator"]
        elif field_name in ANNOTATOR_ONLY_FIELDS:
            allowed_groups = [ANNOTATOR_GROUP]
        else:
            allowed_groups = ["Admin", "Author"]
            if field_name in ANNOTATOR_ALLOWED_FIELDS:
                # Annotators work the sets they are scoped to; the per-set check is
                # `_assert_set_access` in each handler.
                allowed_groups.extend(["Annotator"])
        if not _caller_in_groups(event, tuple(allowed_groups)):
            logger.warning(
                f"Forbidden: caller attempted '{field_name}' without "
                f"{'/'.join(allowed_groups)} group"
            )
            raise PermissionError(
                f"Unauthorized: '{field_name}' requires "
                f"{' or '.join(allowed_groups)} group"
            )
        admin_only = _admin_only_inputs_sent(field_name, event.get("arguments"))
        if admin_only and not _caller_in_groups(event, ("Admin",)):
            logger.warning(
                f"Forbidden: caller sent Admin-only input to '{field_name}': "
                f"{', '.join(admin_only)}"
            )
            raise PermissionError(
                f"Unauthorized: only an Admin can set {', '.join(admin_only)} "
                f"with '{field_name}'"
            )

    if field_name == "addTestSet":
        return add_test_set(event["arguments"])
    elif field_name == "createEmptyTestSet":
        return create_empty_test_set(event["arguments"])
    elif field_name == "addTestSetFromUpload":
        return add_test_set_from_upload(event["arguments"])
    elif field_name == "addDocumentsToTestSet":
        return _labels_changed(
            event["arguments"],
            add_documents_to_test_set(event["arguments"]),
            copying=True,
        )
    elif field_name == "addDocumentsToTestSetByKey":
        return _labels_changed(
            event["arguments"],
            add_documents_to_test_set_by_key(event["arguments"], event),
            copying=True,
        )
    elif field_name == "addDocumentsToTestSetFromUpload":
        return _labels_changed(
            event["arguments"],
            add_documents_to_test_set_from_upload(event["arguments"]),
            copying=True,
        )
    elif field_name == "updateTestSet":
        return update_test_set(event["arguments"])
    elif field_name == "removeDocumentsFromTestSet":
        result = remove_documents_from_test_set(event["arguments"])
        _forget_documents(event["arguments"])
        return _labels_changed(event["arguments"], result)
    elif field_name == "clearDraftLabels":
        return _labels_changed(
            event["arguments"], clear_draft_labels(event["arguments"])
        )
    elif field_name == "resetTestSetLabels":
        return _labels_changed(
            event["arguments"], reset_test_set_labels(event["arguments"])
        )
    elif field_name == "deleteTestSets":
        result = delete_test_sets(event["arguments"])
        for test_set_id in event["arguments"].get("testSetIds") or []:
            _drop_summaries(test_set_id)
        return result
    elif field_name == "getTestSets":
        return get_test_sets()
    elif field_name == "listTestSetQueues":
        return list_test_set_queues(event)
    elif field_name == "claimTestSetDocument":
        _assert_set_access(event, event["arguments"].get("testSetId") or "")
        return claim_test_set_document(event["arguments"], event)
    elif field_name == "updateTestSetQueue":
        return update_test_set_queue(event["arguments"])
    elif field_name == "saveTestSetDocumentSection":
        _assert_set_access(event, event["arguments"].get("testSetId") or "")
        _assert_assignee(event, event["arguments"])
        _assert_author_may_edit(event, event["arguments"])
        return save_test_set_document_section(event["arguments"], event)
    elif field_name == "saveTestSetDocumentSectionDraft":
        _assert_set_access(event, event["arguments"].get("testSetId") or "")
        _assert_assignee(event, event["arguments"])
        _assert_author_may_edit(event, event["arguments"])
        return save_test_set_document_section_draft(event["arguments"], event)
    elif field_name == "releaseTestSetDocument":
        _assert_set_access(event, event["arguments"].get("testSetId") or "")
        _assert_assignee(event, event["arguments"])
        return release_test_set_document(event["arguments"], event)
    elif field_name == "getTestSetDocuments":
        # Annotator-reachable: group membership alone would expose other sets.
        _assert_set_access(event, event["arguments"].get("testSetId") or "")
        return get_test_set_documents_page(event)
    elif field_name == "publishTestSetVersion":
        return publish_test_set_version(event["arguments"], event)
    elif field_name == "getTestSetVersions":
        return get_test_set_versions(event["arguments"])
    elif field_name == "generateDraftLabels":
        input_data = event["arguments"].get("input", event["arguments"])
        _assert_named_profile_in_scope(
            event, input_data.get("configVersion"), input_data.get("testSetId")
        )
        if input_data.get("documentClass"):
            # A forced class is the re-extract after a class correction, sent for
            # one document, so it is held to the rule reextractTestSetDocument
            # applies: an Author edits authored ground truth only. Without a
            # forced class the run classifies, as any draft labeling does. The
            # one-document rule generate_draft_labels applies is checked first, so
            # the review-copy lookup runs once.
            object_keys = input_data.get("objectKeys") or []
            if len(object_keys) != 1:
                raise ValueError(
                    "documentClass forces one class onto a whole document, so it "
                    f"needs exactly one objectKey (got {len(object_keys)})"
                )
            _assert_author_may_edit(
                event,
                {"testSetId": input_data.get("testSetId"), "objectKey": object_keys[0]},
            )
        return generate_draft_labels(event["arguments"], event)
    elif field_name == "openTestSetAnnotationDraft":
        # Annotator-reachable: group membership alone would let one annotator open a
        # version transition on a set they were never assigned.
        input_data = event["arguments"].get("input", event["arguments"])
        _assert_set_access(event, input_data.get("testSetId") or "")
        return open_test_set_annotation_draft(event["arguments"], event)
    elif field_name == "updateTestSetDocumentSections":
        # Annotator-reachable: group membership alone would expose other sets.
        input_data = event["arguments"].get("input", event["arguments"])
        _assert_set_access(event, input_data.get("testSetId") or "")
        _assert_assignee(event, input_data)
        _assert_author_may_edit(event, input_data)
        result = update_test_set_document_sections(event["arguments"], event)
        _refresh_summary(input_data.get("testSetId"), input_data.get("objectKey"))
        return result
    elif field_name == "reextractTestSetDocument":
        # Annotator-reachable: group membership alone would expose other sets.
        input_data = event["arguments"].get("input", event["arguments"])
        _assert_set_access(event, input_data.get("testSetId") or "")
        _assert_assignee(event, input_data)
        _assert_author_may_edit(event, input_data)
        _assert_named_profile_in_scope(
            event, input_data.get("configVersion"), input_data.get("testSetId")
        )
        result = reextract_test_set_document(event["arguments"], event)
        _refresh_summary(input_data.get("testSetId"), input_data.get("objectKey"))
        return result
    elif field_name == "getDraftLabelJob":
        # Annotator-reachable: group membership alone would expose other sets' jobs.
        _assert_set_access(event, event["arguments"].get("testSetId") or "")
        return get_draft_label_job(event["arguments"])
    elif field_name == "estimateReviewEffort":
        # Annotator-reachable: group membership alone would expose other sets.
        _assert_set_access(event, event["arguments"].get("testSetId") or "")
        _assert_named_profile_in_scope(
            event,
            event["arguments"].get("configVersion"),
            event["arguments"].get("testSetId"),
        )
        return estimate_review_effort(event["arguments"])
    elif field_name == "getAnnotationQueue":
        return get_annotation_queue(event["arguments"], event)
    elif field_name in ("assignTestSetDocuments", "unassignTestSetDocuments"):
        return test_set_assignment(field_name, event["arguments"], event)
    elif field_name == "listMyTestSetTasks":
        return list_my_test_set_tasks(event)
    elif field_name == "listBucketFiles":
        return list_bucket_files(event["arguments"])
    elif field_name == "validateTestFileName":
        return validate_test_file_name(event["arguments"])
    else:
        raise Exception(f"Unknown field: {field_name}")


def _put_new_test_set_row(item, test_set_id):
    """Write a new set's metadata row, refusing an id that already has one.

    The id is derived from the name, so two names can share it ("My Set" and
    "my-set"). An unconditional put would replace the existing set's record,
    status, description and label state included, while its documents stayed
    in S3 under the same prefix. Every create path goes through here so the
    refusal is the same everywhere: a ``ValueError``, which the API reports as
    a bad argument rather than a server fault.
    """
    try:
        db_client.put_item(item, condition_expression="attribute_not_exists(PK)")
    except Exception as e:
        if getattr(e, "error_code", None) == "ConditionalCheckFailedException" or (
            "ConditionalCheckFailed" in str(e)
        ):
            raise ValueError(f"A test set with id '{test_set_id}' already exists")
        raise


def add_test_set_from_upload(args):
    logger.info(f"Adding test set from zip upload: {args}")

    input_data = args["input"]
    zip_filename = input_data["fileName"]
    description = input_data.get("description", "")  # Optional field
    document_class_type = input_data.get("documentClassType")  # Optional field
    requested_name = (input_data.get("name") or "").strip()

    # One key segment: the archive lands at `<test_set_id>/<fileName>`, the one
    # depth the zip extractor acts on, and a path here would choose a different key
    # inside the set (its baseline, or a published version's snapshot).
    s3_targets.assert_object_name(zip_filename)

    # Validate zip file extension
    if not zip_filename.lower().endswith(".zip"):
        raise ValueError("File must be a zip file")

    # The caller's name wins. This used to be derived from the filename
    # unconditionally, so a user who typed "my-test-set" in the wizard and uploaded
    # Archive.zip got a set called "Archive" — and the wizard's own success toast
    # reported the name it had never sent. Only the suffix is stripped: `.replace`
    # removed *every* occurrence, so "my.zip.backup.zip" lost both.
    derived_name = zip_filename[: -len(".zip")]
    test_set_name = requested_name or derived_name
    if not requested_name:
        # Logged rather than silent: a caller reaching this has no name of its own, and
        # this is the path that produced the wrong name for two releases.
        logger.info(
            f"No name supplied for zip upload '{zip_filename}'; "
            f"falling back to the filename '{derived_name}'"
        )

    # Validate test set name
    if not validate_test_set_name(test_set_name):
        raise ValueError(
            "Test set name can only contain letters, numbers, spaces, hyphens, and underscores (max 50 characters)"
        )

    # Validate description
    if description and not validate_description(description):
        raise ValueError("Description cannot exceed 500 characters")

    test_set_id = f"{test_set_name.replace(' ', '-').lower()}"

    test_set_bucket = os.environ["TEST_SET_BUCKET"]

    # Upload with .zip extension in the test set folder
    key = f"{test_set_id}/{zip_filename}"
    s3_targets.assert_write_target_allowed(
        test_set_bucket, key, s3_targets.resolve_allowed_buckets(), logger=logger
    )

    # Generate presigned URL for zip file. Presign client: the URL goes to the
    # browser, so it must carry the VPC-endpoint host in private deployments.
    presigned_post = s3_presign_client.generate_presigned_post(
        Bucket=test_set_bucket,
        Key=key,
        Fields={"Content-Type": "application/zip"},
        Conditions=[
            ["content-length-range", 1, MAX_ZIP_SIZE_BYTES],
            {"Content-Type": "application/zip"},
        ],
        ExpiresIn=900,  # 15 minutes
    )

    logger.info(f"Generated presigned POST for zip file {key}")

    # Add test set entry to tracking table
    now = datetime.utcnow().isoformat() + "Z"

    item = {
        "PK": f"testset#{test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": now,
        "id": test_set_id,
        "name": test_set_name,
        "description": description,
        "filePattern": "",  # Empty for uploaded test sets
        "source": "uploaded",
        "status": "QUEUED",
        "createdAt": now,
    }

    # Add documentClassType if provided
    if document_class_type:
        item["documentClassType"] = document_class_type

    # Don't set fileCount for uploads - will be added after zip processing

    # Before the URL is returned: a refused id must not leave the caller holding a
    # URL that uploads into the existing set's folder.
    _put_new_test_set_row(item, test_set_id)
    logger.info(f"Created test set {test_set_id} in tracking table with QUEUED status")

    logger.info(
        f"Test set {test_set_id} ready for zip upload - will be processed automatically on upload"
    )

    return {
        "testSetId": test_set_id,
        "presignedUrl": json.dumps(presigned_post),
        "objectKey": key,
    }


#: The buckets a test set's files are copied from; the copier reads the same two.
TEST_SET_SOURCE_BUCKET_TYPES = ("input", "testset")


def add_test_set(args):
    logger.info(f"Adding test set: {args}")
    # Before anything is written: the copier refuses any other value, which would
    # otherwise leave a queued set that fails with no files.
    require_choice("bucketType", args["bucketType"], TEST_SET_SOURCE_BUCKET_TYPES)

    test_set_name = args["name"]
    description = args.get("description", "")  # Optional field
    file_count = args["fileCount"]
    document_class_type = args.get("documentClassType")  # Optional field

    # The caller's count of the files the pattern matched, shown until the copy
    # recounts the set from storage. It is a count, so a negative or non-integer
    # value is a malformed request.
    if (
        isinstance(file_count, bool)
        or not isinstance(file_count, int)
        or file_count < 0
    ):
        raise ValueError("fileCount must be a non-negative integer")

    # Validate test set name
    if not validate_test_set_name(test_set_name):
        raise ValueError(
            "Test set name can only contain letters, numbers, spaces, hyphens, and underscores (max 50 characters)"
        )

    # Validate description
    if description and not validate_description(description):
        raise ValueError("Description cannot exceed 500 characters")

    # Before the row is written: the copier parses this the same way, and a value
    # it cannot read would otherwise leave a queued set that fails with no files.
    parse_modified_after(args.get("modifiedAfter"))

    # Generate test set ID with name format, replace spaces with dashes
    test_set_id = f"{test_set_name.replace(' ', '-').lower()}"

    # Create initial test set record
    now = datetime.utcnow().isoformat() + "Z"

    item = {
        "PK": f"testset#{test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": now,
        "id": test_set_id,
        "name": test_set_name,
        "description": description,
        "filePattern": args["filePattern"],
        "fileCount": file_count,
        "source": "uploaded",
        "status": "QUEUED",
        "createdAt": now,
    }

    # Add documentClassType if provided
    if document_class_type:
        item["documentClassType"] = document_class_type

    # Before the copy is queued, so a refused id copies nothing into that set.
    _put_new_test_set_row(item, test_set_id)
    logger.info(f"Created test set {test_set_id} in tracking table")

    # Send file copying job to SQS queue
    import boto3

    sqs = boto3.client("sqs")
    queue_url = os.environ["TEST_SET_COPY_QUEUE_URL"]

    message_body = {
        "testSetId": test_set_id,
        "filePattern": args["filePattern"],
        "bucketType": args["bucketType"],
        "trackingTable": os.environ["TRACKING_TABLE"],
    }
    if args.get("modifiedAfter"):
        message_body["modifiedAfter"] = args["modifiedAfter"]

    sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(message_body))

    logger.info(
        f"Queued test set creation job for {test_set_id} with pattern '{args['filePattern']}'"
    )

    result = {
        "id": test_set_id,
        "name": test_set_name,
        "description": description,
        "filePattern": args["filePattern"],
        "fileCount": file_count,
        "source": "uploaded",
        "status": "QUEUED",
        "createdAt": now,
    }

    # Add documentClassType to response if provided
    if document_class_type:
        result["documentClassType"] = document_class_type

    return result


KEEP_MARKER = ".keep"


def _write_keep_marker(test_set_id):
    """Keep ``<id>/`` listable while the set has no documents.

    getTestSets deletes the row of any COMPLETED set whose S3 prefix has vanished,
    so a set whose last document was removed would vanish with it. The marker
    carries no meaning of its own; ``.source`` cannot double as it because that
    marker's presence means "synthetic".
    """
    s3_client.put_object(
        Bucket=os.environ["TEST_SET_BUCKET"],
        Key=f"{test_set_id}/{KEEP_MARKER}",
        Body=b"",
    )


def _object_exists(bucket, key):
    """True when ``key`` exists in ``bucket``; any error other than not-found raises."""
    try:
        s3_client.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in (
            "404",
            "NoSuchKey",
            "NotFound",
        ):
            return False
        raise


def _has_keep_marker(client, bucket, test_set_id):
    """True when ``<id>/.keep`` exists: the set was created empty or emptied on purpose."""
    try:
        client.head_object(Bucket=bucket, Key=f"{test_set_id}/{KEEP_MARKER}")
        return True
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in (
            "404",
            "NoSuchKey",
            "NotFound",
        ):
            return False
        raise


def create_empty_test_set(args):
    """Create a COMPLETED test set with no documents, to be grown from its page.

    Unlike ``add_test_set`` nothing is queued: there is no copy to wait for, so the
    row is COMPLETED at once and the set is immediately usable as a destination for
    a bucket pattern, a zip upload or generated documents.
    """
    test_set_name = args["name"]
    description = args.get("description") or ""
    document_class_type = args.get("documentClassType")

    if not validate_test_set_name(test_set_name):
        raise ValueError(
            "Test set name can only contain letters, numbers, spaces, hyphens, and underscores (max 50 characters)"
        )
    if description and not validate_description(description):
        raise ValueError("Description cannot exceed 500 characters")

    test_set_id = test_set_name.replace(" ", "-").lower()
    now = datetime.utcnow().isoformat() + "Z"
    item = {
        "PK": f"testset#{test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": now,
        "id": test_set_id,
        "name": test_set_name,
        "description": description,
        "filePattern": "",
        "fileCount": 0,
        "source": "uploaded",
        "status": "COMPLETED",
        "labelState": "unlabeled",
        "createdAt": now,
    }
    if document_class_type:
        item["documentClassType"] = document_class_type

    _put_new_test_set_row(item, test_set_id)
    # After the row: a marker without a row is a stray folder discovery ignores,
    # while a row without a marker is reaped on the next getTestSets.
    _write_keep_marker(test_set_id)
    logger.info(f"Created empty test set {test_set_id}")

    result = {
        "id": test_set_id,
        "name": test_set_name,
        "description": description,
        "filePattern": "",
        "fileCount": 0,
        "source": "uploaded",
        "status": "COMPLETED",
        "labelState": "unlabeled",
        "createdAt": now,
    }
    if document_class_type:
        result["documentClassType"] = document_class_type
    return result


MAX_KEYS_PER_ADD = 500


def _mark_test_set_updating(table, test_set_id):
    """Move a COMPLETED set to UPDATING for an append, refusing any other status.

    Conditional because the caller's COMPLETED check is a read: a delete or another
    append that took the set since then must not have its row turned back into one
    with files arriving. A refusal is a ``ValueError``, as the read's is.
    """
    try:
        table.update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression=(
                "SET #status = :status, statusUpdatedAt = :now REMOVE lastAddResult"
            ),
            ConditionExpression="#status = :completed",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":status": "UPDATING",
                ":completed": "COMPLETED",
                ":now": datetime.utcnow().isoformat() + "Z",
            },
        )
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        raise ValueError(
            f"Test set '{test_set_id}' is no longer in COMPLETED status"
        ) from None


def _begin_test_set_append(test_set_id):
    """Look up a COMPLETED test set and mark it UPDATING for an append job.

    statusUpdatedAt is what makes the job reapable: without it a set whose copier
    dies sits in UPDATING forever, because _reap_abandoned_test_sets has no way to
    tell a slow copy from an abandoned one.
    """
    item = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})

    if not item:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    if item.get("status") != "COMPLETED":
        raise ValueError(
            f"Test set '{test_set_id}' is not in COMPLETED status (current: {item.get('status')})"
        )

    tracking_table = os.environ["TRACKING_TABLE"]
    table = boto3.resource("dynamodb").Table(tracking_table)
    _mark_test_set_updating(table, test_set_id)
    return item, tracking_table


def _queue_test_set_copy(message_body):
    sqs = boto3.client("sqs")
    sqs.send_message(
        QueueUrl=os.environ["TEST_SET_COPY_QUEUE_URL"],
        MessageBody=json.dumps(message_body),
    )


def _updating_test_set_summary(test_set_id, item):
    return {
        "id": test_set_id,
        "name": item["name"],
        "description": item.get("description", ""),
        "filePattern": item.get("filePattern", ""),
        "fileCount": item.get("fileCount"),
        "status": "UPDATING",
        "createdAt": item["createdAt"],
    }


def add_documents_to_test_set(args):
    logger.info(f"Adding documents to existing test set: {args}")

    test_set_id = args["testSetId"]
    file_pattern = args["filePattern"]
    bucket_type = require_choice(
        "bucketType", args["bucketType"], TEST_SET_SOURCE_BUCKET_TYPES
    )

    # Before the set is claimed for the append, so a cutoff the copier cannot
    # read is a 400 here rather than a set marked UPDATING and then failed.
    parse_modified_after(args.get("modifiedAfter"))

    item, tracking_table = _begin_test_set_append(test_set_id)

    message_body = {
        "testSetId": test_set_id,
        "filePattern": file_pattern,
        "bucketType": bucket_type,
        "trackingTable": tracking_table,
        "mode": "append",
    }
    if args.get("modifiedAfter"):
        message_body["modifiedAfter"] = args["modifiedAfter"]

    _queue_test_set_copy(message_body)

    logger.info(
        f"Queued append job for test set {test_set_id} with pattern '{file_pattern}'"
    )

    return _updating_test_set_summary(test_set_id, item)


def _normalize_object_keys(raw_keys):
    if not isinstance(raw_keys, list) or not raw_keys:
        raise ValueError("objectKeys must be a non-empty list of document keys")
    seen = set()
    keys = []
    for key in raw_keys:
        if not isinstance(key, str) or not key.strip():
            raise ValueError("objectKeys must contain only non-empty strings")
        key = key.strip()
        if key.startswith("/") or key.endswith("/") or "/../" in f"/{key}/":
            raise ValueError(f"Invalid document key: {key}")
        if key not in seen:
            seen.add(key)
            keys.append(key)
    if len(keys) > MAX_KEYS_PER_ADD:
        raise ValueError(
            f"At most {MAX_KEYS_PER_ADD} documents can be added in one request "
            f"({len(keys)} selected)"
        )
    return keys


_SELECTION_REFUSED = (
    "Access denied: one or more of the selected documents cannot be added to a "
    "test set. Only documents that finished processing, under a configuration "
    "profile you can access, can be added."
)
_BATCH_GET_LIMIT = 100


def _caller_config_scope(event):
    """The caller's ``allowedConfigVersions``, or None when unrestricted.

    Admins and direct IAM invocations (no ``identity``) are unrestricted and never
    looked up. For everyone else the lookup fails CLOSED: a scope that cannot be
    evaluated is refused, not treated as unrestricted.
    """
    identity = event.get("identity") if event else None
    if identity is None or _caller_in_groups(event, ("Admin",)):
        return None
    claims = identity.get("claims") or {}
    try:
        return resolve_allowed_config_versions(
            caller_email_from_claims(claims),
            caller_sub=caller_sub_from_claims(claims),
            users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
            dynamodb=boto3.resource("dynamodb"),
        )
    except ScopeLookupError as e:
        logger.error(
            "Denying a test-set request: configuration scope could not be resolved: %s",
            e,
        )
        raise PermissionError(
            "Unauthorized: your configuration scope could not be verified"
        ) from e


def _assert_named_profile_in_scope(event, config_version, test_set_id=None):
    """Refuse a configuration profile the caller NAMES outside their scope.

    ``generateDraftLabels``, ``reextractTestSetDocument`` and
    ``estimateReviewEffort`` accept an optional ``configVersion``: the first two run
    that profile's pipeline over the set's documents, the third reads that profile's
    calibration curve. A named profile is held to the caller's
    ``allowedConfigVersions`` as on ``startTestRun`` and ``updateConfiguration``.

    The set's own profile is the exception, named or not: with no ``configVersion``
    the operation uses it unchecked, because the set itself is governed by
    ``allowedTestSets`` (``_assert_set_access``), and the web UI names it explicitly
    on a re-extract. Refusing it when named and serving it when omitted would refuse
    the UI's ordinary call for no difference in what runs. Only a profile OTHER than
    the set's own is checked. Admins are not looked up.
    """
    if not config_version:
        return
    allowed = _caller_config_scope(event)
    if scope_allows(allowed, config_version):
        return
    if test_set_id:
        meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
        if meta and _resolve_set_config_version(test_set_id, meta)[0] == config_version:
            return
    logger.warning(
        "Refusing a test-set operation: the named configuration profile is "
        "outside the caller's scope"
    )
    raise ResourceAccessDenied(
        f"Unauthorized: configuration profile '{config_version}' is not in your "
        "allowed scope"
    )


def _document_rows(object_keys):
    rows = {}
    keys = [{"PK": f"doc#{k}", "SK": "none"} for k in object_keys]
    for start in range(0, len(keys), _BATCH_GET_LIMIT):
        for row in db_client.batch_get_items(keys[start : start + _BATCH_GET_LIMIT]):
            key = row.get("ObjectKey") or str(row.get("PK", "")).removeprefix("doc#")
            rows[key] = row
    return rows


def _enforce_selection_scope(event, object_keys):
    """Refuse the whole selection unless every document may be added.

    A document may be added when it has a tracking row, finished processing, and
    was processed under a profile the caller's ``allowedConfigVersions`` admits
    (checked with ``scope_allows``, which denies a missing profile name whenever a
    scope is set). The refusal names no document and no reason, so a scoped caller
    cannot use it to learn which keys exist or where they sit.
    """
    allowed_config_versions = _caller_config_scope(event)
    rows = _document_rows(object_keys)
    for key in object_keys:
        row = rows.get(key)
        if (
            row is None
            or row.get("ObjectStatus") != "COMPLETED"
            or not scope_allows(allowed_config_versions, row.get("ConfigVersion"))
        ):
            logger.warning(
                "Rejecting addDocumentsToTestSetByKey: a selected document is "
                "missing, unfinished, or outside the caller's scope"
            )
            # Per-object, so it is raised as ResourceAccessDenied: the caller holds
            # Admin or Author (the dispatcher's floor admitted them) and it is the
            # DOCUMENTS they selected that are refused. The dispatcher labels it
            # `authzControl: "resource"`, which is what lets a consumer tell this
            # apart from a group refusal — the same 403/Unauthorized carried both
            # meanings, and the live RBAC matrix reported this check working as a
            # group-check failure (issue #1308). Status, errorType and message are
            # unchanged.
            raise ResourceAccessDenied(_SELECTION_REFUSED)


def add_documents_to_test_set_by_key(args, event=None):
    test_set_id = args["testSetId"]
    object_keys = _normalize_object_keys(args.get("objectKeys"))
    logger.info(
        f"Adding {len(object_keys)} selected document(s) to test set {test_set_id}"
    )

    _enforce_selection_scope(event, object_keys)

    item, tracking_table = _begin_test_set_append(test_set_id)

    _queue_test_set_copy(
        {
            "testSetId": test_set_id,
            "objectKeys": object_keys,
            "bucketType": "input",
            "trackingTable": tracking_table,
            "mode": "append",
        }
    )

    logger.info(
        f"Queued append job for test set {test_set_id} with {len(object_keys)} key(s)"
    )

    return _updating_test_set_summary(test_set_id, item)


def add_documents_to_test_set_from_upload(args):
    logger.info(f"Adding documents to test set from zip upload: {args}")

    input_data = args["input"]
    test_set_id = input_data["testSetId"]
    zip_filename = input_data["fileName"]

    # Same rule as add_test_set_from_upload: the archive is named, not placed.
    s3_targets.assert_object_name(zip_filename)
    s3_targets.assert_object_name(test_set_id, what="testSetId")

    # Validate zip file extension
    if not zip_filename.lower().endswith(".zip"):
        raise ValueError("File must be a zip file")

    # Look up existing test set
    item = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})

    if not item:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    if item.get("status") != "COMPLETED":
        raise ValueError(
            f"Test set '{test_set_id}' is not in COMPLETED status (current: {item.get('status')})"
        )

    # Update status to UPDATING. statusUpdatedAt is what makes this reapable: without
    # it a set whose copier dies sits in UPDATING forever, because
    # _reap_abandoned_test_sets has no way to tell a slow copy from an abandoned one.
    tracking_table = os.environ["TRACKING_TABLE"]
    table = boto3.resource("dynamodb").Table(tracking_table)
    _mark_test_set_updating(table, test_set_id)

    test_set_bucket = os.environ["TEST_SET_BUCKET"]

    # Upload with .zip extension in the test set folder
    key = f"{test_set_id}/{zip_filename}"
    s3_targets.assert_write_target_allowed(
        test_set_bucket, key, s3_targets.resolve_allowed_buckets(), logger=logger
    )

    # Generate presigned URL for zip file. Presign client: the URL goes to the
    # browser, so it must carry the VPC-endpoint host in private deployments.
    presigned_post = s3_presign_client.generate_presigned_post(
        Bucket=test_set_bucket,
        Key=key,
        Fields={"Content-Type": "application/zip"},
        Conditions=[
            ["content-length-range", 1, MAX_ZIP_SIZE_BYTES],
            {"Content-Type": "application/zip"},
        ],
        ExpiresIn=900,  # 15 minutes
    )

    logger.info(f"Generated presigned POST for append zip file {key}")

    return {
        "testSetId": test_set_id,
        "presignedUrl": json.dumps(presigned_post),
        "objectKey": key,
    }


# ---------------------------------------------------------------------------
# Versioning: a test set has a mutable working draft (the SK='metadata' item)
# plus zero or more immutable published versions (SK='version#<n>'). Publishing
# writes the version row *and* copies the set's baselines to
# ``{id}/versions/{n}/baseline/``, so the number names bytes that cannot change
# afterwards; by default it also marks the version the "active reference", the
# reference point the Test Sets table reports (which version a run scores against
# is chosen per run — see test_runner).
#
# The copy belongs here because this is the call that promises a version's
# content. Deferring it to whenever annotation next opens a draft preserves
# whatever the baselines are *then*, which is a different set of labels if
# anything rewrote them in between — draft labelling rewrites them wholesale.
#
# Test sets with no version items read as latestVersion=0 / activeReference=None,
# so no backfill is required.
# ---------------------------------------------------------------------------


def _version_sk(n):
    return f"version#{int(n):06d}"


def _list_version_items(test_set_id, consistent=False):
    """Return all version items for a test set, ascending by version number.

    ``consistent`` is for the one caller whose answer decides whether to publish again
    (``_version_for_client_token``): an eventually consistent read inside the winner's
    replication window would report no version and send a retry down the refusal path. It is
    deliberately not the default — ``get_test_set_versions`` reads the same rows for display
    and would double its cost for no benefit.
    """
    from boto3.dynamodb.conditions import Key as DDBKey

    tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
    items = []
    query_kwargs = {
        "KeyConditionExpression": (
            DDBKey("PK").eq(f"testset#{test_set_id}")
            & DDBKey("SK").begins_with("version#")
        ),
    }
    if consistent:
        query_kwargs["ConsistentRead"] = True
    while True:
        resp = tracking_table.query(**query_kwargs)
        items.extend(resp.get("Items", []))
        if "LastEvaluatedKey" not in resp:
            break
        query_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    items.sort(key=lambda it: it.get("versionNumber", 0))
    return items


def _version_to_result(item, has_stored_labels=None):
    return {
        "testSetId": item.get("testSetId"),
        "version": item.get("versionNumber"),
        "label": item.get("label"),
        "notes": item.get("notes"),
        "fileCount": item.get("fileCount"),
        "createdAt": item.get("createdAt"),
        "createdBy": item.get("createdBy"),
        # How many baseline objects publishing copied into this version. **null** means the
        # version was published before publishing copied anything; zero means the set
        # genuinely had no labels yet. Provenance, not the answer to "can a run score
        # against this version" — for that, read hasStoredLabels.
        "snapshotObjectCount": item.get("snapshotObjectCount"),
        # Whether ``{id}/versions/{n}/baseline/`` holds anything, which is the only
        # question that decides what a run pinned to this version scores against: the file
        # copier stages the prefix when it is non-empty and falls back to the set's current
        # labels when it is not. It is **not** derivable from snapshotObjectCount in either
        # direction — a version published before publishing copied anything has no count
        # and yet does have bytes once annotation backfilled them, and a version published
        # from a set with no labels yet has a count of zero and no bytes at all.
        "hasStoredLabels": has_stored_labels,
    }


def get_test_set_versions(args):
    """List the immutable published versions of a test set (ascending).

    Probes each version's snapshot prefix, because whether a version has stored labels is
    what decides whether pinning a run to it does anything, and the row cannot answer it
    (see ``hasStoredLabels``). One LIST per version, and a set has a handful of versions —
    the same order of cost as the query that fetched them.
    """
    test_set_id = args["testSetId"]
    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    results = []
    for item in _list_version_items(test_set_id):
        version = _as_int(item.get("versionNumber"))
        stored = (
            _version_snapshot_exists(test_set_bucket, test_set_id, version)
            if version
            else None
        )
        results.append(_version_to_result(item, has_stored_labels=stored))
    return results


def _publish_claim_key(test_set_id, client_token):
    return {"PK": f"testset#{test_set_id}", "SK": f"publishclaim#{client_token}"}


# When a claim can be assumed abandoned. The resolver's Timeout is 60s, so no attempt can
# still be running past that; 120s leaves 60s of slack.
#
# ⚠️ This is a wall-clock comparison between two Lambda instances — one wrote ``claimedAt``,
# another reads it — so it rests on their clocks agreeing. They are NTP-synced and the slack
# is 60s against skew normally measured in milliseconds, but the threshold is **not** relied
# on for correctness, only for liveness: it decides whether to wait or to proceed. Whether
# proceeding would duplicate a version is a separate question, answered by the version row
# (see ``_version_for_client_token``).
#
# What the row check can and cannot do is worth stating precisely. It stops a *third* and
# later attempt, because by then a row exists. It cannot stop a *second* one running
# concurrently with the first, because such an attempt exists only in the window before any
# row does — which is why both the takeover and the release are conditional writes, so two
# callers cannot both conclude they own one claim. What bounds the damage if one ever does get
# through is that each attempt copies to the prefix of its own reserved version number: two
# overlapping attempts cannot corrupt one another's snapshot, and the visible outcome is a
# duplicate version row, never a lost or mixed one.
#
# The relationship to the function's Timeout is asserted against the deployed value by
# ``test_the_stale_threshold_stays_clear_of_the_deployed_timeout`` rather than trusted here.
_PUBLISH_CLAIM_STALE_SECONDS = 120

# Claims are transient bookkeeping, so they are given the tracking table's TTL rather than
# accumulating one row per publish forever. Cleanup only: DynamoDB's TTL deletion is
# best-effort and can lag by days, so nothing here may depend on a claim having expired.
_PUBLISH_CLAIM_TTL_SECONDS = 24 * 60 * 60


def _version_for_client_token(test_set_id, client_token):
    """The version already published under this token, if there is one.

    The durable record of an attempt, and the reason the claim alone is not enough. An
    attempt can be killed between writing its version row and recording that row on its
    claim; and a failure releases its claim even when the write it failed on had in fact
    landed server-side. Either way the claim understates what happened and the row does not,
    so the row is what decides whether a retry republishes.
    """
    for item in _list_version_items(test_set_id, consistent=True):
        if item.get("clientToken") == client_token:
            return item
    return None


def _new_publish_claim(test_set_id, client_token):
    return {
        **_publish_claim_key(test_set_id, client_token),
        "ItemType": "testset_publish_claim",
        "claimedAt": datetime.now(timezone.utc).isoformat(),
        "ExpiresAfter": int(time.time()) + _PUBLISH_CLAIM_TTL_SECONDS,
    }


def _take_over_publish_claim(test_set_id, client_token, observed):
    """Replace a claim nothing can still be using.

    Returns the new ``claimedAt``, or ``None`` if another caller got there first.

    Conditional on the claim still carrying the ``claimedAt`` that was read. Written
    unconditionally, two retries that read the same abandoned claim would both conclude they
    own it, both find no version row, and both publish.
    """
    from boto3.dynamodb.conditions import Attr

    claim = _new_publish_claim(test_set_id, client_token)
    observed_at = (observed or {}).get("claimedAt")
    condition = (
        Attr("claimedAt").eq(observed_at)
        if observed_at
        else Attr("claimedAt").not_exists()
    )
    tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
    try:
        tracking_table.put_item(Item=claim, ConditionExpression=condition)
        return claim["claimedAt"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        logger.info(
            f"Lost the race to take over the publish claim on test set '{test_set_id}'; "
            "another attempt owns it now"
        )
        return None


def _release_publish_claim(test_set_id, client_token, claimed_at):
    """Give up a claim this attempt owns, so a failure does not lock the token out.

    Conditional on still owning it. An unconditional delete can land *after* a retry has
    claimed cleanly — the release is issued before the dispatcher gives up, and nothing orders
    the two — and would then delete the retry's claim, leaving a third attempt free to run
    concurrently with the second.
    """
    from boto3.dynamodb.conditions import Attr

    tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
    try:
        tracking_table.delete_item(
            Key=_publish_claim_key(test_set_id, client_token),
            ConditionExpression=Attr("claimedAt").eq(claimed_at),
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        logger.info(
            f"Publish claim on test set '{test_set_id}' is no longer this attempt's; "
            "leaving it for whoever owns it now"
        )


def _claim_publish_attempt(test_set_id, client_token):
    """Take ownership of one publish attempt.

    Returns ``(held_by_other, my_claimed_at)``, exactly one of which is set: the existing claim
    if another attempt owns it, otherwise the ``claimedAt`` this call wrote, which
    ``_release_publish_claim`` needs so a failure gives up only its own claim.

    The conditional write is what makes this work while the first attempt is in flight. A
    check against written version rows cannot: at the moment the dispatcher gives up on its
    invoke, the resolver is still executing and its row does not exist yet.
    """
    key = _publish_claim_key(test_set_id, client_token)
    claim = _new_publish_claim(test_set_id, client_token)
    try:
        db_client.put_item(claim, condition_expression="attribute_not_exists(SK)")
        return None, claim["claimedAt"]
    except DynamoDBError as e:
        # `db_client` is idp_common's DynamoDBClient, which TRANSLATES botocore's
        # ClientError into DynamoDBError carrying `.error_code`. Catching ClientError
        # here therefore caught nothing the deployed artifact raises, so every branch
        # below — the version replay, the stale-claim takeover, the "already running"
        # refusal — was unreachable whenever a claim existed, and a retry got a 500.
        # The offline suite could not see it: the fixture substituted put_item with a
        # direct moto call, which raises the ClientError this used to catch.
        if e.error_code != "ConditionalCheckFailedException":
            raise
    except ClientError as e:
        # Kept for a caller that passes a raw boto3 table, as the takeover and release
        # helpers below do.
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise

    existing = db_client.get_item(key) or {}
    if _as_int(existing.get("versionNumber")):
        # Handed back for the caller to reconcile against the version row, since only the
        # caller knows whether that version still exists.
        return existing, None

    age = _claim_age_seconds(existing.get("claimedAt"))
    if age is None or age > _PUBLISH_CLAIM_STALE_SECONDS:
        logger.warning(
            f"Taking over a publish claim on test set '{test_set_id}' (age {age}s); no "
            "attempt can still be running, and whether one already produced a version is "
            "decided by the version row rather than by this"
        )
        mine = _take_over_publish_claim(test_set_id, client_token, existing)
        return (None, mine) if mine else (existing, None)

    return existing, None


def _parse_utc_timestamp(value):
    """An ISO-8601 timestamp read from a record, as an aware UTC datetime, or ``None``.

    Writers of these records do not agree on a form. The resolver and the dataset
    deployers write ``utcnow().isoformat() + "Z"``; the extensions write
    ``now(timezone.utc).isoformat()``, with or without ``+00:00`` swapped for ``Z``; a
    folder discovered in S3 takes its object's ``LastModified.isoformat()``, which
    carries ``+00:00``. A stamp with no offset at all is read as UTC, which is what
    every naive writer here meant. Comparing an aware value with a naive one raises
    ``TypeError``, so every age check goes through this helper rather than
    ``fromisoformat`` directly. (``fromisoformat`` reads a trailing ``Z`` itself from
    Python 3.11; this function runs on 3.12.) ``None`` for anything missing or unreadable; what that
    means is the caller's decision.
    """
    if not value:
        return None
    try:
        stamped = datetime.fromisoformat(str(value).strip())
        if stamped.tzinfo is None:
            return stamped.replace(tzinfo=timezone.utc)
        # Inside the try: an offset that carries the instant past year 9999 in UTC
        # raises OverflowError here.
        return stamped.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _claim_age_seconds(claimed_at):
    """Seconds since a claim was taken, or ``None`` if that cannot be determined.

    ``None`` means "treat as abandoned": an unparseable or missing timestamp is a claim
    nothing can reason about, and leaving it in place would lock the token out permanently.
    """
    stamped = _parse_utc_timestamp(claimed_at)
    if stamped is None:
        return None
    return (datetime.now(timezone.utc) - stamped).total_seconds()


def publish_test_set_version(args, event=None):
    """Freeze the current test-set state into a new immutable version.

    Both halves of "freeze": the version row records the number, label and file count,
    and the set's baselines are copied to ``{id}/versions/{n}/baseline/`` so the number
    refers to bytes. A run pinned to the version reads that prefix (see
    ``test_file_copier._resolve_baseline_folder``), so what it scores against cannot be
    changed by later annotation or by a draft-labelling run.

    The copy is bounded and refused rather than truncated for a set too large to
    snapshot inside one request; see ``_snapshot_baselines``. It happens after the
    version number is reserved and before the version row is written, so a failure
    leaves a numbering gap rather than a version whose content was never captured.

    Optionally (default true) set the new version as the active reference. The
    metadata pointer tracks latestVersion / publishedVersion / activeReference.

    ``clientToken`` makes a retry safe, and has to do so while the first attempt is **still
    running**. The dispatcher's 20s bound is a read timeout on its own invoke, not a
    cancellation: at the 504 this function is still executing, up to its 60s Timeout, and
    will go on to write the version row. So a caller can be told the publish failed and
    retry while the work that will succeed is in flight, and a token compared against
    already-written version rows would find nothing and publish a second version and a
    second full copy of the labels.

    The token is therefore **claimed** before any work, with a conditional write that only
    one caller can win (``_claim_publish_attempt``). A retry that loses the race is told the
    attempt is in progress; once the winner records its version number on the claim, a retry
    gets that version back. A claim is released if the attempt fails, and one older than the
    function could possibly still be running is taken over, so a killed attempt cannot lock
    the token out.
    """
    input_data = args.get("input", args)
    test_set_id = input_data["testSetId"]
    label = input_data.get("label")
    notes = input_data.get("notes")
    set_active = input_data.get("setAsActiveReference", True)
    client_token = input_data.get("clientToken")

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    if (_as_int(meta.get("fileCount")) or 0) <= 0:
        raise ValueError(
            f"Test set '{test_set_id}' has no documents; add documents before "
            "publishing a version"
        )

    my_claimed_at = None
    if client_token:
        held_by_other, my_claimed_at = _claim_publish_attempt(test_set_id, client_token)

        # Consulted whether or not this call owns the claim, because the version row is the
        # durable record and the claim is not: an attempt can die between the two writes, and
        # a released claim does not prove the write it failed on never landed.
        already = _version_for_client_token(test_set_id, client_token)
        if already is not None:
            landed = _as_int(already.get("versionNumber"))
            if held_by_other is None:
                # We hold the claim, so record what the row says and let later retries take
                # the cheap path instead of waiting for this claim to look abandoned.
                db_client.update_item(
                    key=_publish_claim_key(test_set_id, client_token),
                    update_expression="SET versionNumber = :v",
                    expression_attribute_values={":v": landed},
                )
            logger.info(
                f"Test set '{test_set_id}' already has version {landed} for this client "
                "token; returning it rather than publishing again"
            )
            replay = _version_to_result(
                already,
                has_stored_labels=_version_snapshot_exists(
                    os.environ["TEST_SET_BUCKET"], test_set_id, landed
                ),
            )
            replay["activeReference"] = _as_int(meta.get("activeReference"))
            return replay

        if held_by_other is not None:
            if _as_int(held_by_other.get("versionNumber")):
                # The claim names a version and the lookup above found none, so the row it
                # names is gone. Refusing would lock the token out for good, so the claim is
                # treated as abandoned — conditionally, so a racing retry cannot also take it.
                logger.warning(
                    f"Publish claim on test set '{test_set_id}' names version "
                    f"{held_by_other.get('versionNumber')}, whose row no longer exists; "
                    "treating the claim as abandoned and publishing a new version"
                )
                my_claimed_at = _take_over_publish_claim(
                    test_set_id, client_token, held_by_other
                )
                if my_claimed_at is None:
                    raise ValueError(
                        f"A publish of test set '{test_set_id}' for this attempt is already "
                        "running. It may still succeed — wait for it to finish rather than "
                        "publishing again."
                    )
            else:
                # In flight, and it has produced no version yet. Publishing now would
                # duplicate the work that attempt is about to finish, which is the whole
                # failure this token exists to prevent.
                raise ValueError(
                    f"A publish of test set '{test_set_id}' for this attempt is already "
                    "running. It may still succeed — wait for it to finish rather than "
                    "publishing again."
                )

    # Everything from here to the version row is the work a claim covers. A failure
    # releases the claim, so a retry can attempt the publish again instead of being told
    # forever that one is in progress; the reserved number stays spent, which is the same
    # numbering gap a failed version write already leaves.
    try:
        # Reserve the version number with an atomic ADD before writing the version
        # item. Deriving it from the read above would be a read-modify-write race in
        # which two concurrent publishes both write version N+1, the second
        # overwriting the first's "immutable" version. attribute_exists(PK) stops
        # update_item upserting metadata for a set deleted since the read.
        tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
        try:
            reserve = tracking_table.update_item(
                Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
                UpdateExpression="ADD latestVersion :one",
                ExpressionAttributeValues={":one": 1},
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="UPDATED_NEW",
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ResourceNotFound(f"Test set '{test_set_id}' not found")
            raise
        next_version = int(reserve["Attributes"]["latestVersion"])

        # Copy the labels this version names, before the row that names them exists. A
        # failure here leaves the reserved number unused — the same numbering gap a failed
        # version write leaves — rather than a published version pointing at no bytes.
        snapshot_count = _snapshot_baselines(
            os.environ["TEST_SET_BUCKET"], test_set_id, next_version
        )

        now = datetime.utcnow().isoformat() + "Z"
        created_by = None
        if event:
            try:
                created_by = event.get("identity", {}).get("claims", {}).get("email")
            except Exception:
                created_by = None

        version_item = {
            "PK": f"testset#{test_set_id}",
            "SK": _version_sk(next_version),
            "ItemType": "testset_version",
            "testSetId": test_set_id,
            "versionNumber": next_version,
            "label": label or f"v{next_version}",
            "notes": notes or "",
            "source": meta.get("source"),
            "fileCount": meta.get("fileCount"),
            # The configuration the set's labels were produced under (#759): the
            # bound field was never written, so this used to be always null.
            "configVersion": _resolve_set_config_version(test_set_id, meta)[0],
            # What was copied, recorded on the row so "is this version's content actually
            # frozen?" is answerable without listing S3. A row missing this attribute was
            # published before publishing copied anything.
            "snapshotObjectCount": snapshot_count,
            # Recorded so a retry of this same publish returns this version instead of making
            # another one. Absent when the caller supplied no token.
            **({"clientToken": client_token} if client_token else {}),
            "createdAt": now,
            "createdBy": created_by,
        }
        # Versions are immutable, even if the counter were rewound by hand.
        db_client.put_item(
            version_item, condition_expression="attribute_not_exists(SK)"
        )
    except Exception:
        if client_token and my_claimed_at:
            _release_publish_claim(test_set_id, client_token, my_claimed_at)
        raise

    # The claim now names the version it produced, so a retry replays it rather than being
    # told an attempt is running.
    if client_token:
        db_client.update_item(
            key=_publish_claim_key(test_set_id, client_token),
            update_expression="SET versionNumber = :v",
            expression_attribute_values={":v": next_version},
        )

    # Pointers are advanced only after the version item exists, so a failed version
    # write leaves a numbering gap rather than a pointer to a missing version, and
    # only ever forwards, since concurrent publishes can arrive out of order. A
    # failed condition means a newer publish won and is not an error here.
    pointer_expr = "SET publishedVersion = :v"
    pointer_values = {":v": next_version}
    if set_active:
        pointer_expr += ", activeReference = :v"
    # And the open transition has landed, so it stops being open. Leaving draftVersion
    # set would have the annotate view reporting a transition toward a version that
    # already exists, and would stop the next annotation session snapshotting.
    pointer_expr += " REMOVE draftVersion"
    try:
        tracking_table.update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression=pointer_expr,
            ExpressionAttributeValues=pointer_values,
            ConditionExpression=(
                "attribute_not_exists(publishedVersion) OR publishedVersion < :v"
            ),
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        logger.info(
            f"Test set '{test_set_id}' pointers already at a version newer than "
            f"{next_version}; leaving them unchanged"
        )
        # The pointers stay, but the transition this publish closes must still
        # close: the REMOVE rode on the conditional update and was lost with it,
        # leaving the annotate view reporting an open draft toward a version that
        # now exists.
        tracking_table.update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression="REMOVE draftVersion",
        )

    logger.info(
        f"Published test set '{test_set_id}' version {next_version} "
        f"(active={set_active}, {snapshot_count} baseline object(s) frozen)"
    )
    # Known without a probe: this call did the copy, so the prefix holds exactly what it
    # copied. Zero objects means the set had no labels to freeze and the prefix is empty.
    result = _version_to_result(version_item, has_stored_labels=snapshot_count > 0)
    result["activeReference"] = (
        next_version if set_active else meta.get("activeReference")
    )
    return result


def _version_needs_backfill(test_set_id, version):
    """Whether ``version`` was published before publishing copied anything.

    That is a version row with no ``snapshotObjectCount`` attribute. A row that has
    the attribute recorded what its publish froze, and a count of zero is an answer,
    not a gap. A missing row is not backfilled either: there is no version to
    describe.
    """
    row = db_client.get_item(
        {"PK": f"testset#{test_set_id}", "SK": _version_sk(version)}
    )
    return bool(row) and "snapshotObjectCount" not in row


def _version_snapshot_exists(test_set_bucket, test_set_id, version):
    """Whether ``{id}/versions/{version}/baseline/`` already holds objects.

    One LIST capped at a single key — the same probe
    ``test_file_copier._resolve_baseline_folder`` uses to decide which baseline folder a
    pinned run scores against, so the two agree on what "this version has content"
    means.
    """
    listing = s3_client.list_objects_v2(
        Bucket=test_set_bucket,
        Prefix=f"{test_set_id}/versions/{int(version)}/baseline/",
        MaxKeys=1,
    )
    return bool(listing.get("KeyCount"))


def _snapshot_baselines(test_set_bucket, test_set_id, version):
    """Copy the live baselines to ``{id}/versions/{version}/baseline/``.

    Server-side copies, paginated: a 2000-document set has thousands of baseline
    objects, which is exactly why this runs when a version is published rather than on
    every save. Returns the number of objects copied.

    Idempotent by overwrite: re-copying the same keys is harmless, so a retry after a
    partial failure converges instead of needing cleanup. That property is not a licence
    to re-run it over a version that already has content — see
    ``open_test_set_annotation_draft``.
    """
    source_prefix = f"{test_set_id}/baseline/"
    dest_prefix = f"{test_set_id}/versions/{int(version)}/baseline/"

    keys = []
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=test_set_bucket, Prefix=source_prefix):
        for obj in page.get("Contents", []) or []:
            key = obj["Key"]
            if not key.endswith("/"):
                keys.append(key)

    if len(keys) > _SNAPSHOT_MAX_OBJECTS:
        # Refused with a reason rather than left to time out. The pointer is written
        # after the copy, so an oversize set would otherwise fail with a generic
        # error and fail identically on every retry — permanently unable to start
        # annotating, with nothing saying why.
        raise ValueError(
            f"Test set '{test_set_id}' has {len(keys)} baseline objects, more than "
            f"the {_SNAPSHOT_MAX_OBJECTS} that can be snapshotted within one request. "
            "Publishing a version of a set this large needs an asynchronous snapshot, "
            "which is not available yet."
        )

    def _copy(key):
        s3_client.copy_object(
            Bucket=test_set_bucket,
            CopySource={"Bucket": test_set_bucket, "Key": key},
            Key=f"{dest_prefix}{key[len(source_prefix) :]}",
        )

    # Bounded fan-out. Each copy is server-side, so the cost is a round trip, and
    # this runs inside a synchronous request the dispatcher abandons after 20s: a
    # sequential pass over a few thousand objects did not fit, and left the draft
    # unrecorded while the resolver kept copying to its own timeout. Sixteen at a
    # time fits the ceiling above; beyond that this belongs in an asynchronous job
    # the UI polls. `list()` re-raises the first failure, so a partial snapshot is
    # reported as an error rather than as a version.
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=_SNAPSHOT_CONCURRENCY
    ) as pool:
        list(pool.map(_copy, keys))
    copied = len(keys)

    logger.info(
        f"Snapshotted {copied} baseline object(s) for test set '{test_set_id}' "
        f"as version {version}"
    )
    return copied


def open_test_set_annotation_draft(args, event=None):
    """Open the version transition that annotating a test set commits you to.

    Starting annotation on a set, even one that already has ground truth, commits to a
    new version of it, and the queue link should name that transition.

    Annotation writes straight to ``{id}/baseline/``, so a run stamped
    ``TestSetVersion = 3`` is reproducible only if version 3's labels were copied
    somewhere before they were edited. This makes the transition explicit and records
    what it moves away from:

      * ``baseVersion`` is the state being left. A set that has never been published gets
        its arriving labels published as a version first — the "even if we still have
        ground truth" case, and the common one for an uploaded set.
      * ``draftVersion`` is ``baseVersion + 1``, recorded on the metadata row. The queue
        link carries it, so a link says which transition it belongs to.

    **The copy belongs to publishing, not to this call.** ``publish_test_set_version``
    freezes the baselines as part of recording a version, so by the time a draft opens,
    ``baseVersion`` already refers to bytes. Copying again here is what made a published
    version mutable: it replaced the version's labels with whatever the live baselines
    were at that later moment, which is a different set of labels whenever anything
    rewrote them in between — draft labelling rewrites them wholesale. So the copy runs
    here only as a **backfill**, for a version published before publishing copied
    anything, where the alternative is a number that refers to nothing at all.

    Idempotent: opening a draft that is already open returns it and copies nothing, which
    matters because two annotators can press Start annotating on the same set, and
    because the second press after a reload must not snapshot again.
    """
    input_data = args.get("input", args)
    test_set_id = input_data["testSetId"]

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    existing_draft = _as_int(meta.get("draftVersion"))
    if existing_draft:
        # Already open. Returning it unchanged keeps the annotate view's on-entry call
        # cheap and stops a second reviewer opening a second transition.
        base = existing_draft - 1
        logger.info(
            f"Test set '{test_set_id}' already has draft version {existing_draft}; "
            "returning it"
        )
        return {
            "testSetId": test_set_id,
            "baseVersion": base,
            "draftVersion": existing_draft,
            "snapshotObjectCount": 0,
            "alreadyOpen": True,
        }

    published = None
    base_version = _as_int(meta.get("publishedVersion"))
    if not base_version:
        # Never published. Publishing the arriving state first is what stops the labels
        # a set was uploaded with from being the thing that gets overwritten with no
        # record of what they were.
        published = publish_test_set_version(
            {
                "input": {
                    "testSetId": test_set_id,
                    "label": "As uploaded",
                    "notes": "Captured automatically before annotation began.",
                    # Not the active reference: that would let an annotator's Start
                    # annotating decide which version every future run of the set
                    # scores against, a choice publishTestSetVersion reserves for
                    # Admin/Author. Runs default to the set's current labels and pin
                    # a version only when asked (see test_runner), so nothing needs
                    # this pointer moved here.
                    "setAsActiveReference": False,
                }
            },
            event,
        )
        base_version = int(published["version"])
        logger.info(
            f"Test set '{test_set_id}' had no published version; captured its current "
            f"labels as version {base_version} before opening a draft"
        )

    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    if published is not None:
        # The publish above froze the baselines as part of recording the version.
        copied = int(published.get("snapshotObjectCount") or 0)
    elif not _version_needs_backfill(test_set_id, base_version):
        # Publishing recorded what it froze, zero objects included: a version published
        # while the set held no labels has no stored labels by design, and a pinned run
        # of it falls back to the current labels with the picker saying so. Filling it
        # here would freeze labels written after it was published.
        copied = 0
    elif _version_snapshot_exists(test_set_bucket, test_set_id, base_version):
        # Already frozen, by the publish that created it. Re-copying here would replace
        # the version's labels with the current ones.
        copied = 0
    else:
        # Published before publishing copied anything: the number refers to nothing, and
        # capturing the current state is the most that can still be done for it. It is
        # not the state that was published, and nothing can recover that — the version
        # row's missing snapshotObjectCount is what distinguishes the two.
        copied = _snapshot_baselines(test_set_bucket, test_set_id, base_version)
        logger.warning(
            f"Test set '{test_set_id}' version {base_version} had no baseline snapshot; "
            f"captured the current labels ({copied} object(s)) before opening a draft. "
            "These are the labels as they stand now, not necessarily the labels that "
            "version was published with."
        )

    # publish_test_set_version reserves ``latestVersion + 1``, and a failed version
    # write leaves a gap by design, so ``publishedVersion + 1`` can name a number the
    # next publish will never create. Follow the same counter it does.
    draft_version = max(_as_int(meta.get("latestVersion")) or 0, base_version) + 1
    # Written after the snapshot: a failure part-way leaves no draft pointer, so the
    # next call retries the copy rather than annotating against a version whose content
    # was never captured.
    #
    # Conditional because the `existing_draft` check above is a read and this is the
    # write, and between the two a second annotator can have opened the same
    # transition -- two people pressing Start annotating on one set, which is the
    # only thing that calls this. (It is *not* called on entering the annotate view:
    # the workspace deliberately asks rather than opening a transition on arrival,
    # and a UI test pins that it is never reached from a `useEffect`. So the window
    # is two deliberate presses, not every page load.) Both then read no draft, both
    # compute a `draft_version`, and the later write replaces the earlier one: the
    # pointer names one transition while two were opened, and the queue links handed
    # to the first annotator belong to a transition the metadata row no longer
    # mentions. The condition is the same statement the early return makes, evaluated
    # where it can be relied on -- `draftVersion` is only ever SET here and REMOVEd
    # by publishing, never stored as zero, so `attribute_not_exists` and "no draft
    # open" are the same fact.
    #
    # ⚠️ **It does not cover a set that has never been published, and that residual is
    # measured rather than theoretical.** On that path the branch above calls
    # `publish_test_set_version`, and publishing *removes* `draftVersion` as part of
    # committing its transition. So if the other caller's whole open lands before
    # this one's publish, this call's own publish clears the winner's pointer and the
    # condition is then true: both callers return `alreadyOpen: False`, two
    # transitions are opened, and the row names only the later one -- exactly the loss
    # this condition closes everywhere else. Closing it needs the publish and the
    # claim to be one atomic step, which is a restructure of this function rather than
    # a stronger condition: no predicate over the row can distinguish "nobody has
    # claimed" from "I just removed the claim myself". It is bounded to the first
    # annotation session of a set, after which the guard holds. See the test named
    # for it.
    try:
        db_client.update_item(
            key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            update_expression="SET draftVersion = :d",
            expression_attribute_values={":d": draft_version},
            condition_expression="attribute_not_exists(draftVersion)",
        )
    except DynamoDBError as e:
        if e.error_code != "ConditionalCheckFailedException":
            raise
        # Somebody opened the transition first. Returning theirs is what the early
        # return above would have done had the read seen it, so this is the same
        # answer rather than a new failure. The snapshot this call took is wasted
        # and harmless -- it copied a published version's labels to where they
        # already were.
        fresh = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
        winner = _as_int((fresh or {}).get("draftVersion"))
        if not winner:
            # No draft to return: a publish committed the transition in the same
            # window, which is the one thing that removes the attribute. The state
            # this call computed no longer describes the set, and the annotate
            # view's next on-entry call opens the right transition against the new
            # base, so raising is the honest answer rather than writing anyway.
            raise
        logger.info(
            f"Test set '{test_set_id}': another caller opened draft version "
            f"{winner} first; returning it instead of version {draft_version}"
        )
        return {
            "testSetId": test_set_id,
            "baseVersion": winner - 1,
            "draftVersion": winner,
            "snapshotObjectCount": 0,
            "alreadyOpen": True,
        }

    logger.info(
        f"Opened annotation draft {draft_version} for test set '{test_set_id}' "
        f"(base {base_version}, {copied} baseline object(s) snapshotted)"
    )
    return {
        "testSetId": test_set_id,
        "baseVersion": base_version,
        "draftVersion": draft_version,
        "snapshotObjectCount": copied,
        "alreadyOpen": False,
    }


# ---------------------------------------------------------------------------
# Draft labeling: run the active config over a test set's documents to produce
# machine-generated ground-truth candidates ("draft labels") with per-field
# confidence, which a human then reviews and confirms.
#
# A labeling job is an ordinary test run whose results are harvested back into the
# test set's baseline/ prefix. Reusing the scoring pipeline rather than a second
# extraction path keeps confidence semantics identical to the ones scoring runs and
# the estimator rely on.
#
# The job item is SK='labeljob#<testRunId>' under the test set's PK, so jobs are
# listable per set and expire with it.
# ---------------------------------------------------------------------------


def _label_job_sk(test_run_id):
    return f"labeljob#{test_run_id}"


def _as_int(value):
    """Coerce a DynamoDB number (Decimal) to int; None stays None."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _label_jobs(test_set_id):
    """Every labeling job recorded for a set, oldest first.

    Job items are per-run (SK ``labeljob#{runId}``), so they accumulate rather than
    overwrite — which is what makes per-document run resolution possible without
    storing a new map.
    """
    jobs = []
    start_key = None
    for _ in range(20):
        page = db_client.query(
            key_condition_expression="PK = :pk AND begins_with(SK, :sk)",
            expression_attribute_values={
                ":pk": f"testset#{test_set_id}",
                ":sk": "labeljob#",
            },
            exclusive_start_key=start_key,
        )
        jobs.extend(page.get("Items") or [])
        next_key = page.get("LastEvaluatedKey")
        if not next_key or next_key == start_key:
            break
        start_key = next_key
    return oldest_first(jobs)


def _drafting_run_ids(test_set_id, meta):
    """Every test run that drafted labels for a set, oldest first.

    :func:`idp_common.testset_label_jobs.drafting_run_ids` over the set's job
    records and its ``labelJobId`` pointer. One list for the configuration and the
    fingerprint resolvers here and for the test-execution aggregation's
    self-measurement guard, so they agree on which runs drafted a set (#1746,
    #1757). A FAILED job drafted nothing and is left out of it, as the review-run
    resolver below passes over one.
    """
    return drafting_run_ids(_label_jobs(test_set_id), (meta or {}).get("labelJobId"))


def _run_id_by_object_key(test_set_id, meta=None):
    """Which labeling run produced each document's pipeline copy.

    Review keys are ``{runId}/{filename}``, so this cannot be a single per-set
    pointer: re-extracting one document creates a one-document run, and resolving
    the whole set through that run's id makes every *other* document look
    unprocessed — no review key, no claim state, "not ready to annotate" for work
    that is in fact ready.

    Later jobs win, so a re-extracted document points at its newest run while its
    neighbours keep theirs. A job with no explicit ``objectKeys`` covered the whole
    set, and is applied as a default for documents no later job names. A failed
    section-scoped re-extract is passed over.

    ``meta`` is the set's metadata item, for sets drafted before job records
    existed, whose run is named only by the ``labelJobId`` pointer. The pointer is
    used only while the set has no job record at all: starting a job repoints it,
    so once one exists the pointer names that job — a failed section re-extract the
    loop below passes over, on a set with no other record (#1728). The run a job's
    pointer replaced is kept on the job as ``previousLabelJobId``; when the oldest
    job's is not itself a recorded job, it is that legacy drafting run, and it is
    the default for documents no job names.
    """
    jobs = _label_jobs(test_set_id)
    if not jobs:
        return {}, (meta or {}).get("labelJobId") or None
    per_doc = {}
    default_run = legacy_drafting_run(jobs)
    for job in jobs:
        run_id = job.get("jobId")
        if not run_id:
            continue
        if job.get("status") == "FAILED":
            # A job is FAILED only when it labeled nothing, so the harvest marked
            # none of its copies as a test-set document and a review saved on one
            # would reach nothing. Its copy may not match the labels at all either:
            # a re-extract whose run ignored the forced grouping or class (Bedrock
            # Data Automation mode) has the pipeline's own sections and class. The
            # run before it is still the one that matches the labels.
            continue
        object_keys = job.get("objectKeys") or []
        if object_keys:
            for key in object_keys:
                per_doc[key] = run_id
        else:
            default_run = run_id
    return per_doc, default_run


def _harvest_active_label_job(test_set_id, meta):
    """Advance the set's most recent labeling job and return its current state.

    Labels are harvested on read, so every caller that displays a job must drive
    the harvest or the job never progresses. Best-effort: a harvest failure must
    not fail the queue, which still works for already-labeled documents.

    All in-flight jobs share one time budget, since the caller is a single request
    and copying results is S3-bound. That budget is the queue's share of its own
    request, so the harvest stops in time for the queue to be read after it; the
    workspace re-reads the queue while a job runs, and each read continues it.
    """
    # Every non-terminal job, not just the one the set's pointer names: a
    # one-document re-extract repoints it, and harvesting only the pointer would
    # orphan a full run still in flight — its remaining documents would never
    # reach the baseline.
    jobs = [
        j
        for j in _label_jobs(test_set_id)
        if j.get("status") not in ("COMPLETED", "FAILED")
    ]
    if not jobs:
        pointer = meta.get("labelJobId")
        if not pointer:
            return None
        return db_client.get_item(
            {"PK": f"testset#{test_set_id}", "SK": _label_job_sk(pointer)}
        )

    deadline = time.monotonic() + QUEUE_HARVEST_TIME_BUDGET_SECONDS
    harvested = []
    for job in jobs:
        try:
            harvested.append(_harvest_label_job(job, deadline=deadline))
        except _LabelJobGone:
            continue  # deleted by a label reset since it was listed: not a job now
        except Exception as e:  # noqa: BLE001
            logger.error(
                f"Queue harvest failed for labeling job {job.get('jobId')}: {e}"
            )
            harvested.append(job)
    if not harvested:
        return None

    # Report the job the UI is tracking when it is one of these, else the newest,
    # so a progress banner follows the run the user started.
    pointer = meta.get("labelJobId")
    for job in harvested:
        if job.get("jobId") == pointer:
            return job
    return harvested[-1]


def _documents_needing_labels(test_set_id):
    """Object keys with no ground truth of their own.

    A document already carrying ground truth (uploaded, generated or reviewed) is
    excluded, because the harvester declines to overwrite anything but a machine
    draft — labeling it would pay for inference that gets discarded.

    Returns ``(needs_labels, already_labeled_count)``.
    """
    needs = []
    already = 0
    next_token = None

    while True:
        page = get_test_set_documents(
            {"testSetId": test_set_id, "limit": 200, "nextToken": next_token}
        )
        for doc in page.get("documents") or []:
            # A draft is replaceable, so a drafted document is still a candidate.
            if doc.get("labelSource") in (None, LABEL_SOURCE_DRAFT):
                needs.append(doc["objectKey"])
            else:
                already += 1
        next_token = page.get("nextToken")
        if not next_token:
            break

    return needs, already


def _runner_on_behalf_of(event, test_set_id, meta):
    """The caller's scope, for the test runner to check the profile it resolves.

    A draft-label or re-extract run that names no profile runs the ACTIVE one, which
    only the runner resolves, so the scope check on that profile has to happen there.
    The resolver invokes the runner with no ``identity`` (which would also re-apply
    the runner's own group map), so it passes the caller's verified claims here
    instead: only what ``resolve_allowed_config_versions`` reads, under a ``claims``
    key so the runner's event log redacts them.

    ``exemptProfile`` is the set's own profile, which ``_assert_named_profile_in_scope``
    serves unchecked because the set is governed by ``allowedTestSets``.

    Returns None for a caller with no ``identity`` (a direct IAM invocation of this
    resolver), which the runner then treats as it does any direct invocation. A
    request through the REST API always carries an ``identity``.
    """
    identity = (event or {}).get("identity")
    if identity is None:
        return None
    claims = identity.get("claims") or {}
    groups = groups_from_claim(claims.get("cognito:groups"))
    exempt = None
    if "Admin" not in groups:
        exempt = _resolve_set_config_version(test_set_id, meta)[0]
    return {
        "claims": {
            SCOPE_KEY_CLAIM: caller_email_from_claims(claims),
            SCOPE_SUB_CLAIM: caller_sub_from_claims(claims),
            "cognito:groups": list(groups),
        },
        "exemptProfile": exempt,
    }


def generate_draft_labels(
    args,
    event=None,
    *,
    forced_sections=None,
    section_id=None,
    section_expected=None,
    reextract=False,
):
    """Start a labeling job: run the active config over a test set's documents.

    Returns immediately with a jobId (the underlying test run id); the caller
    polls getDraftLabelJob, which harvests results as documents finish. Existing
    labels are only replaced when they are themselves machine drafts, so
    re-running never clobbers reviewed or hand-uploaded ground truth.

    Without an explicit ``objectKeys``, only documents that need labels are
    processed; labeling the rest would spend inference on results the harvester
    then refuses to write.

    ``forced_sections``, ``section_id`` and ``section_expected`` are keyword-only and
    set only by ``reextract_test_set_document`` for a section-scoped re-extract: the
    encoded grouping the run builds instead of classifying, the one section whose
    label the harvest replaces, and the class and page indices that section must
    come back with (``{"class": ..., "pages": [...]}``). They are deliberately not read from ``input``, so
    the public ``generateDraftLabels`` operation cannot reach them.
    """
    input_data = args.get("input", args)
    test_set_id = input_data["testSetId"]
    config_version = input_data.get("configVersion")
    config_revision = input_data.get("configRevision")
    object_keys = input_data.get("objectKeys") or []
    # Forces the class for this run's documents instead of classifying them. Meant
    # for a single-document re-extract after a class correction, and enforced as
    # such below: the operation is reachable with this field directly.
    document_class = input_data.get("documentClass")

    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not validate_document_class(document_class):
        raise ValueError(
            f"Invalid document class: expected up to {_DOCUMENT_CLASS_MAX_LEN} "
            "characters of letters, digits, spaces, hyphens or underscores"
        )

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    file_count = int(meta.get("fileCount", 0) or 0)
    if file_count <= 0:
        raise ValueError(f"Test set '{test_set_id}' has no documents to label")

    if forced_sections:
        # Built by reextract_test_set_document from one document's baseline, so it
        # describes exactly that document and nothing else.
        if len(object_keys) != 1 or document_class or not section_id:
            raise ValueError(
                "A forced section grouping needs exactly one objectKey and a "
                "sectionId, and no documentClass"
            )
    elif document_class:
        # A forced class replaces classification for every document in the run, so
        # it is limited to the one document a reviewer corrected, and to a document
        # with one section (see _single_section_keys_for_forced_class).
        if len(object_keys) != 1:
            raise ValueError(
                "documentClass forces one class onto a whole document, so it needs "
                f"exactly one objectKey (got {len(object_keys)})"
            )
        _single_section_keys_for_forced_class(
            os.environ["TEST_SET_BUCKET"], test_set_id, object_keys[0]
        )

    already_labeled = 0
    if not object_keys:
        object_keys, already_labeled = _documents_needing_labels(test_set_id)
        if not object_keys and already_labeled:
            raise ValueError(
                f"Every document in '{test_set_id}' already has ground truth "
                f"({already_labeled} document(s)) — there is nothing to draft-label. "
                "Run a test to score the pipeline against it instead."
            )
        if already_labeled:
            logger.info(
                f"Draft labeling {len(object_keys)} document(s) in {test_set_id}; "
                f"skipping {already_labeled} that already have ground truth"
            )

    # The test runner is the single owner of run creation, config capture and
    # version pinning, so the run is delegated to it rather than built here.
    runner_arn = os.environ["TEST_RUNNER_FUNCTION_ARN"]
    run_input = {
        "testSetId": test_set_id,
        "context": "Draft labeling run",
        # Suppresses baseline staging (and therefore evaluation) for this run.
        "draftLabeling": True,
    }
    if config_version:
        run_input["configVersion"] = config_version
        # Drafting under a pinned revision matters for the same reason scoring
        # does: a later save must not change what the labels were drafted with.
        if config_revision is not None:
            run_input["configRevision"] = config_revision
    if object_keys:
        run_input["objectKeys"] = object_keys
    if document_class:
        run_input["documentClass"] = document_class
    if forced_sections:
        run_input["documentSections"] = forced_sections

    runner_event = {
        "info": {"fieldName": "startTestRun"},
        "arguments": {"input": run_input},
    }
    on_behalf_of = _runner_on_behalf_of(event, test_set_id, meta)
    if on_behalf_of is not None:
        runner_event["onBehalfOf"] = on_behalf_of

    lambda_client = boto3.client("lambda")
    response = lambda_client.invoke(
        FunctionName=runner_arn,
        InvocationType="RequestResponse",
        # No 'identity' key: a service-to-service invoke, already authorized for
        # generateDraftLabels by group above. The caller's profile scope travels in
        # 'onBehalfOf', so the runner checks the profile it actually resolves.
        Payload=json.dumps(runner_event).encode("utf-8"),
    )
    payload = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError"):
        if isinstance(payload, dict) and payload.get("errorType") == "PermissionError":
            # The runner refused the caller's scope on the profile it resolved, so
            # this is an access refusal (403), not a failure to start the run.
            raise ResourceAccessDenied(
                payload.get("errorMessage") or "Access denied by the test runner"
            )
        raise Exception(f"Failed to start labeling run: {payload}")

    test_run_id = payload["testRunId"]
    now = datetime.utcnow().isoformat() + "Z"
    started_by = None
    if event:
        started_by = (event.get("identity") or {}).get("claims", {}).get("email")

    job_item = {
        "PK": f"testset#{test_set_id}",
        "SK": _label_job_sk(test_run_id),
        "ItemType": "testset_label_job",
        "testSetId": test_set_id,
        "jobId": test_run_id,
        "status": "RUNNING",
        "configVersion": config_version,
        "configRevision": config_revision,
        "total": len(object_keys) or file_count,
        "labeled": 0,
        "objectKeys": object_keys,
        "skippedAlreadyLabeled": already_labeled,
        "createdAt": now,
        "startedBy": started_by,
    }
    if reextract:
        # The harvest deletes the draft of each section it writes back: a re-extract
        # supersedes the edits saved over the fields it replaces (D34). A Generate
        # draft labels run keeps drafts.
        job_item["reextract"] = True
    if document_class:
        # The harvest writes the run's result only if the run applied this class
        # (_write_draft_labels_for_doc): Bedrock Data Automation mode does not.
        job_item["forcedClass"] = document_class
    if meta.get("labelJobId"):
        # The pointer is about to name this job. On a set drafted before job
        # records existed it is the only record of the drafting run, which stays
        # the review run of every document this job does not replace
        # (_run_id_by_object_key).
        job_item["previousLabelJobId"] = meta["labelJobId"]
    if forced_sections:
        # The harvest replaces only this section's label, and only if the run kept
        # it as asked (_harvest_label_job).
        job_item["sectionId"] = section_id
        if section_expected:
            job_item["sectionClass"] = section_expected["class"]
            job_item["sectionPages"] = list(section_expected["pages"])
    db_client.put_item(job_item)

    # Recorded on the set so progress survives the user navigating away. The
    # drafting run's resolved config version is not stored here: labelJobId IS a
    # test run id, so testrun#{labelJobId}.ConfigVersion already carries it,
    # resolved by the runner even when the caller passed none.
    db_client.update_item(
        key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
        update_expression="SET labelJobId = :j, labelJobStatus = :s",
        expression_attribute_values={":j": test_run_id, ":s": "RUNNING"},
    )

    logger.info(
        f"Started draft-labeling job {test_run_id} for test set {test_set_id} "
        f"({job_item['total']} document(s), configVersion={config_version})"
    )
    return _label_job_to_result(job_item)


def reextract_test_set_document(args, event=None):
    """Re-run extraction for one document after its class was corrected.

    Correcting the class leaves the fields beneath it extracted against the wrong
    schema, so the document is re-run and the ordinary harvest replaces its draft
    labels.

    Runs as a one-document labeling job rather than via ``processChanges``: labels
    are harvested from the job named by the set's ``labelJobId``, so a document
    reprocessed outside a job would never reach the baseline. Going through a job
    also keeps the harvest's overwrite safety, pruning and curve bookkeeping.

    The corrected class is applied in **two** places, and both are load-bearing:

    1. Sent into the run, which stamps it as S3 metadata on the copied document so
       the classification step uses it instead of classifying. This is what makes
       extraction run against the class the reviewer chose.
    2. Written onto the existing baseline up front, so a run that never completes
       still records the correction, and so a reviewed label is demoted (the
       harvest refuses to overwrite ``reviewed-human``).

    Step 2 alone used to be the whole implementation, and it silently did not
    work: the run classifies from the input document and never sees the test set's
    baseline, so the pipeline re-derived the original class and the harvest wrote
    it back over the pin. The observable result was the demotion sticking while
    the correction vanished, leaving fields extracted under the old schema beside
    a "Re-extracted as X" success message.

    A whole-document corrected class is refused on a document whose baseline has
    more than one section. Both writes above are document-wide — the stamp touches
    every section and the forced run produces a single section over every page — so
    on a packet a correction to one section would rewrite the class of all of them
    and then collapse the grouping.

    ``sectionId`` is how one section of a packet is re-extracted instead
    (:func:`_reextract_one_section`): the run is given the document's whole
    grouping with only that section's class corrected, and the harvest replaces
    only that section's label.
    """
    input_data = args.get("input", args)
    test_set_id = input_data["testSetId"]
    object_key = input_data["objectKey"]
    document_class = input_data.get("documentClass")
    section_id = input_data.get("sectionId")

    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not validate_document_class(document_class):
        raise ValueError(
            f"Invalid document class: expected up to {_DOCUMENT_CLASS_MAX_LEN} "
            "characters of letters, digits, spaces, hyphens or underscores"
        )

    if section_id is not None and section_id != "":
        if not isinstance(section_id, str) or not _SECTION_ID_RE.fullmatch(section_id):
            raise ValueError(
                "Invalid sectionId: expected up to 64 letters, digits, hyphens or "
                "underscores"
            )
        if not document_class:
            raise ValueError(
                "sectionId re-extracts one section under a corrected class, so it "
                "needs a documentClass"
            )

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    if section_id:
        return _reextract_one_section(
            test_set_bucket,
            test_set_id,
            object_key,
            section_id,
            document_class,
            meta,
            input_data.get("configVersion"),
            event,
        )
    if document_class:
        # Refused before the stamp below writes anything; generate_draft_labels
        # repeats the check for callers that reach it directly.
        section_keys = _single_section_keys_for_forced_class(
            test_set_bucket, test_set_id, object_key
        )
        _set_baseline_document_class(
            test_set_bucket,
            test_set_id,
            object_key,
            document_class,
            section_keys,
            editor=_caller_editor(event),
        )

    # Reuse the config that drafted the set's labels, so one document is not
    # re-extracted under a different config than its neighbours. Read from the
    # drafting run rather than the set: labelJobId is a test run id, and the runner
    # resolved the version there even when the original call passed none. (This
    # previously read a labelJobConfigVersion attribute that was never written, so
    # the fallback silently did nothing.)
    config_version, _ = _resolve_set_config_version(
        test_set_id, meta, input_data.get("configVersion")
    )
    result = generate_draft_labels(
        {
            "input": {
                "testSetId": test_set_id,
                "objectKeys": [object_key],
                "configVersion": config_version,
                # The correction has to reach the PIPELINE, not just the baseline.
                # Stamping it on the baseline alone does not work: the run
                # classifies from the input document, which never sees the test
                # set's baseline, and the harvest then writes the pipeline's own
                # class back over the pin. The visible result was the demotion
                # sticking while the corrected class silently disappeared, and
                # fields still extracted under the old schema.
                "documentClass": document_class,
            }
        },
        event,
        reextract=True,
    )
    logger.info(
        f"Re-extracting {object_key} in {test_set_id} as "
        f"'{document_class or 'its existing class'}' via job {result['jobId']}"
    )
    return result


def _reextract_one_section(
    test_set_bucket,
    test_set_id,
    object_key,
    section_id,
    document_class,
    meta,
    config_version,
    event,
):
    """Re-extract one section of a document under a corrected class (#1699).

    The run processes the whole document, but with its grouping forced rather than
    classified: every section keeps the pages, class and id its baseline records,
    and the targeted section gets ``document_class``. That keeps the run's copy of
    the document a faithful one — the review flow keys on it section by section —
    and the harvest then replaces only the targeted section's label, so every
    other section's ground truth is left exactly as it was. The cost is that
    extraction runs over every section, not just the one written back.

    Everything is checked before anything is written: the grouping has to be
    complete and readable, or the run would not reproduce the document's other
    sections, and it has to fit in the object metadata that carries it.
    """
    existing = _read_baseline_sections(test_set_bucket, test_set_id, object_key)
    if section_id not in existing:
        raise ValueError(
            f"'{object_key}' has no section '{section_id}'"
            + (
                f" (it has {', '.join(sorted(existing, key=_section_sort_key))})"
                if existing
                else ""
            )
        )

    grouping = []
    for sid, (_key, parsed) in existing.items():
        indices = (parsed.get("split_document") or {}).get("page_indices")
        doc_class = parsed.get("document_class")
        current_class = doc_class.get("type") if isinstance(doc_class, dict) else None
        cls = document_class if sid == section_id else current_class
        if not isinstance(indices, list) or not indices:
            raise ValueError(
                f"Section '{sid}' of '{object_key}' records no pages, so a "
                "re-extract could not keep it as it is. Fix its pages in Edit Page "
                "Grouping first."
            )
        if not cls:
            raise ValueError(
                f"Section '{sid}' of '{object_key}' has no class, so a re-extract "
                "could not keep it as it is. Set its class in Edit Page Grouping "
                "first."
            )
        grouping.append(
            {"section_id": sid, "classification": cls, "page_indices": indices}
        )
    grouping.sort(key=lambda entry: min(entry["page_indices"]))
    try:
        encoded = encode_forced_sections(grouping)
    except ForcedSectionsError as e:
        raise ValueError(f"Cannot re-extract one section of '{object_key}': {e}") from e

    # Only the targeted section is re-labelled and, if reviewed, demoted; every
    # other section's file is not written at all.
    target_key, target = existing[section_id]
    target_pages = [int(i) for i in target["split_document"]["page_indices"]]
    _set_baseline_document_class(
        test_set_bucket,
        test_set_id,
        object_key,
        document_class,
        [target_key],
        editor=_caller_editor(event),
    )

    config_version, _ = _resolve_set_config_version(test_set_id, meta, config_version)
    result = generate_draft_labels(
        {
            "input": {
                "testSetId": test_set_id,
                "objectKeys": [object_key],
                "configVersion": config_version,
            }
        },
        event,
        forced_sections=encoded,
        section_id=section_id,
        section_expected={"class": document_class, "pages": target_pages},
        reextract=True,
    )
    logger.info(
        f"Re-extracting section {section_id} of {object_key} in {test_set_id} as "
        f"'{document_class}' via job {result['jobId']}, keeping the other "
        f"{len(grouping) - 1} section(s) as they are"
    )
    return result


def _section_sort_key(section_id):
    """Numeric ids in number order, anything else after them."""
    return (0, int(section_id), "") if section_id.isdigit() else (1, 0, section_id)


# A packet with more sections than this is far more likely to be a client bug than a
# real document, and each section is a separate S3 write.
MAX_SECTIONS_PER_DOCUMENT = 200


def _read_baseline_sections(test_set_bucket, test_set_id, object_key):
    """Every section of a document's baseline, as ``{section_id: (key, parsed)}``.

    An unreadable section is fatal here, unlike in ``_set_baseline_document_class``
    where one bad file must not block a class correction. Re-grouping rewrites the
    whole set of sections, so proceeding without knowing what one of them contained
    would discard its field values silently.
    """
    prefix = f"{test_set_id}/baseline/{object_key}/sections/"
    paginator = s3_client.get_paginator("list_objects_v2")
    out = {}
    for page in paginator.paginate(Bucket=test_set_bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if not key.endswith("/result.json"):
                continue
            section_id = key[len(prefix) :].split("/")[0]
            body = s3_client.get_object(Bucket=test_set_bucket, Key=key)["Body"].read()
            out[section_id] = (key, json.loads(body))
    return out


def _validate_regrouping(sections, previously_labelled_pages):
    """Reject a re-grouping that would corrupt or lose ground truth.

    The client validates more than this — it also requires every page of the rendered
    PDF to be assigned, which only it can check, because the server would have to
    parse the document to learn its page count. What the server *can* enforce is that
    nothing already labelled disappears, and that the result is a partition of what it
    is given:

    * no page in two sections, which would make the grouping meaningless;
    * no empty section, which would carry field values belonging to no pages;
    * no page that was previously labelled going missing, which would silently drop
      the ground truth for that page.

    A page the baseline never mentioned *is* allowed in: a split that dropped a page
    entirely is exactly the defect a reviewer is here to fix.
    """
    if not sections:
        raise ValueError("A document must have at least one section")
    if len(sections) > MAX_SECTIONS_PER_DOCUMENT:
        raise ValueError(
            f"Too many sections ({len(sections)}); the maximum is "
            f"{MAX_SECTIONS_PER_DOCUMENT}"
        )

    seen = {}
    section_ids = set()
    for section in sections:
        section_id = str(section.get("sectionId") or "")
        # Sections are keyed by id when the existing baselines are looked up, so a
        # repeated id would write the same baseline content into two section files and
        # renumber around a group that no longer exists. The page-level checks below
        # cannot catch it: both groups' pages are legitimately accounted for.
        if section_id in section_ids:
            raise ValueError(f"Section '{section_id}' appears more than once")
        section_ids.add(section_id)
        indices = section.get("pageIndices")
        if not isinstance(indices, list) or not indices:
            raise ValueError(f"Section '{section_id}' has no pages")
        for raw in indices:
            if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
                raise ValueError(
                    f"Section '{section_id}' has an invalid page index {raw!r}; "
                    "expected a non-negative integer"
                )
            if raw in seen:
                raise ValueError(
                    f"Page index {raw} is in both section '{seen[raw]}' and "
                    f"section '{section_id}'"
                )
            seen[raw] = section_id

    lost = sorted(previously_labelled_pages - set(seen))
    if lost:
        raise ValueError(
            f"Page index{'es' if len(lost) > 1 else ''} {', '.join(map(str, lost))} "
            "would no longer belong to any section, which would discard the ground "
            "truth for those pages"
        )


def update_test_set_document_sections(args, event=None):
    """Re-group a document's pages into sections, keeping every field value.

    The reason this exists: a packet split that grouped pages wrongly makes the
    classification ground truth wrong, and until now there was no way to correct it —
    the editor showed ``page_indices`` read-only. Fixing it by re-running extraction
    would regenerate the field values, which is precisely the annotation loss the
    reviewer is trying to avoid.

    So this writes the grouping and the class and **nothing else**. Each surviving
    section keeps its ``inference_result``, its ``labelSource`` and its
    ``_editHistory`` — a reviewer's corrections are not touched — and a section whose
    pages or class changed gets one ``_editHistory`` entry naming the caller (source
    ``test-set-regroup``). The fields may no longer match their pages afterwards,
    which is true and is why the UI says so and offers an opt-in re-extract rather
    than doing it here.

    ## Sections are renumbered to agree with page order

    Consumers derive a section's group index from its *position in a list*
    (``compute_graded_packet_metrics`` enumerates ``sections_gt``), and nothing
    guarantees that list is in page order. Writing sections as ``1..N`` in first-page
    order makes id order, lexical key order and page order all the same thing, so no
    consumer can disagree about which group a page is in.

    That means rewriting every section file rather than renaming a few. Writes happen
    before deletes, so an interrupted call leaves an extra stale section — visible,
    and recoverable by re-saving — rather than a missing one.

    ## The class the fields were extracted under

    A class change leaves the fields extracted under the previous class, so the
    section records that class as :data:`EXTRACTED_AS_CLASS_KEY` (see
    :func:`_restamp_extracted_as`) and the editor can say so after a reload (#1816).
    It is part of the section's content, so it follows the fields through the
    renumbering exactly as they do; it is returned per section so the editor knows
    it for sections it has not opened.
    """
    input_data = args.get("input", args)
    test_set_id = input_data["testSetId"]
    object_key = input_data["objectKey"]
    incoming = input_data.get("sections") or []

    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    for section in incoming:
        if not validate_document_class(section.get("documentClass")):
            raise ValueError(
                f"Invalid document class: expected up to {_DOCUMENT_CLASS_MAX_LEN} "
                "characters of letters, digits, spaces, hyphens or underscores"
            )

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    in_flight, harvest_failed = _label_job_to_write(test_set_id, object_key)
    if in_flight and harvest_failed:
        raise ValueError(
            f"'{object_key}' still has labels to be written by a re-extract or "
            f"draft-labeling job (job {in_flight.get('jobId')}), and that job's "
            "progress could not be checked, so the page grouping was not saved: "
            "saved now, it could be overwritten by the job. Try again in a few "
            "minutes; if this keeps happening, the job is failing and an "
            "administrator can find why in the test-set resolver's logs."
        )
    if in_flight:
        # The harvest writes the run's sections over the baseline: a whole-document
        # run would overwrite this grouping and prune the sections it adds, and a
        # section-scoped run would fail on it (#1728). The job may also have
        # finished and simply not been harvested to this document within the
        # budget, so the message does not claim it is still running.
        raise ValueError(
            f"'{object_key}' still has labels to be written by a re-extract or "
            f"draft-labeling job (job {in_flight.get('jobId')}), so the page "
            "grouping was not saved: saved now, it would be overwritten by that "
            "job or make it fail. Try again in a minute (a re-extract usually "
            "finishes in under one, and each try also moves the job along), then "
            "open Edit Page Grouping again."
        )

    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    existing = _read_baseline_sections(test_set_bucket, test_set_id, object_key)
    if not existing:
        raise ValueError(
            f"'{object_key}' has no baseline sections to re-group. Generate draft "
            "labels for this test set first."
        )

    previously_labelled = {
        int(index)
        for _key, parsed in existing.values()
        for index in (parsed.get("split_document") or {}).get("page_indices") or []
    }
    _validate_regrouping(incoming, previously_labelled)

    # First-page order, so the ids we assign below agree with page order. Keyed on
    # ``min`` rather than ``pageIndices[0]``: now that a section can carry a manual page
    # order, those differ, and a section's place in the document is where it *starts*, not
    # which of its pages happens to be read first.
    ordered = sorted(incoming, key=lambda sec: min(sec["pageIndices"]))

    prefix = f"{test_set_id}/baseline/{object_key}/sections/"
    written_keys = set()
    # Each written section's EXTRACTED_AS_CLASS_KEY, in ``ordered`` order.
    extracted_as = []
    for position, section in enumerate(ordered, start=1):
        source_id = str(section.get("sectionId") or "")
        _old_key, content = existing.get(source_id, (None, None))
        if content is None:
            # A section the reviewer added. It has no field values yet, and saying so
            # in the data beats writing a plausible-looking empty result.
            content = {"inference_result": {}, "labelSource": LABEL_SOURCE_DRAFT}
            logger.info(
                f"Section '{source_id}' of {object_key} is new; writing it with no "
                "field values"
            )
        content = dict(content)
        before_pages = (content.get("split_document") or {}).get("page_indices")
        before_class = _section_class_type(content)

        split = dict(content.get("split_document") or {})
        # Order-preserving, deliberately. ``page_indices`` records the section's reading
        # order as well as its membership: ``split_accuracy_with_order`` compares the two
        # lists with ``==`` and the graded packet score is half Kendall's Tau over each
        # page's position (see ``stickler_backend/doc_split.py:111``). Sorting here — as
        # this once did — silently discarded authored order on every save, including on a
        # save that only meant to correct a section's class.
        split["page_indices"] = [int(i) for i in section["pageIndices"]]
        content["split_document"] = split

        document_class = section.get("documentClass")
        if document_class:
            _restamp_extracted_as(content, document_class)
            doc_class = dict(content.get("document_class") or {})
            doc_class["type"] = document_class
            content["document_class"] = doc_class

        # The trail names who changed a section's pages or class; a section the
        # renumbering merely moves keeps its trail as it is.
        if (
            split["page_indices"] != before_pages
            or _section_class_type(content) != before_class
        ):
            append_edit_history(
                content, content, _caller_editor(event), "test-set-regroup"
            )

        key = f"{prefix}{position}/result.json"
        s3_client.put_object(
            Bucket=test_set_bucket,
            Key=key,
            Body=json.dumps(content, indent=2).encode("utf-8"),
            ContentType="application/json",
        )
        written_keys.add(key)
        extracted_as.append(content.get(EXTRACTED_AS_CLASS_KEY))

    # After the writes, never before: an interruption should leave a stale extra
    # section rather than a hole.
    for old_key, _content in existing.values():
        if old_key not in written_keys:
            s3_client.delete_object(Bucket=test_set_bucket, Key=old_key)

    # Drafts follow their sections to the new ids, with the new pages and class; a
    # removed section's draft goes. Best-effort: the grouping is already written.
    carried = {str(sec.get("sectionId") or "") for sec in ordered}
    moves = [
        DraftMove(
            from_id=str(section.get("sectionId") or ""),
            to_id=str(position),
            page_indices=[int(i) for i in section["pageIndices"]],
            document_class=section.get("documentClass") or None,
            extracted_as=extracted_as[position - 1],
        )
        for position, section in enumerate(ordered, start=1)
        if str(section.get("sectionId") or "") in existing
    ]
    try:
        _labels().move_drafts(
            test_set_id,
            object_key,
            moves,
            removed=[sid for sid in existing if sid not in carried],
        )
    except Exception as e:  # noqa: BLE001 — the regroup itself succeeded
        logger.warning(f"Could not move the drafts of {test_set_id}/{object_key}: {e}")

    logger.info(
        f"Re-grouped {object_key} in {test_set_id} into {len(ordered)} section(s); "
        f"removed {len(existing) - len(written_keys) if len(existing) > len(written_keys) else 0} "
        "stale section file(s)"
    )
    return {
        "testSetId": test_set_id,
        "objectKey": object_key,
        "sections": [
            {
                "sectionId": str(position),
                "documentClass": section.get("documentClass"),
                # As written, so the client's board reflects what is now on disk.
                "pageIndices": [int(i) for i in section["pageIndices"]],
                "extractedAsClass": extracted_as[position - 1],
            }
            for position, section in enumerate(ordered, start=1)
        ],
    }


def _section_class_type(content):
    """A baseline section's ``document_class.type``, or None."""
    doc_class = content.get("document_class")
    return doc_class.get("type") if isinstance(doc_class, dict) else None


def _restamp_extracted_as(content, new_class):
    """Record on a kept section the class its fields were extracted under (#1816).

    That is the class already recorded, if an earlier regroup recorded one — the
    fields have not been re-extracted since, so a second change (Invoice, then W2,
    then Payslip) still names Invoice — and otherwise the section's class before this
    save. Removed when the new class is that class: the fields match it again. A
    section with no class before has nothing to name. Only a re-extract's write-back
    replaces the fields, and it writes the run's output, which carries no such key;
    see :func:`_set_baseline_document_class` for the section a re-extract does not
    write back.
    """
    recorded = content.get(EXTRACTED_AS_CLASS_KEY)
    if not isinstance(recorded, str) or not recorded:
        doc_class = content.get("document_class")
        recorded = doc_class.get("type") if isinstance(doc_class, dict) else None
    if isinstance(recorded, str) and recorded and recorded != new_class:
        content[EXTRACTED_AS_CLASS_KEY] = recorded
    else:
        content.pop(EXTRACTED_AS_CLASS_KEY, None)


def _clear_draft_extracted_as(test_set_id, object_key, section_id):
    """Drop EXTRACTED_AS_CLASS_KEY from a section's draft. Best-effort: the label
    is already written, and a draft that keeps it only shows a note it should not."""
    try:
        _labels().clear_draft_extracted_as(test_set_id, object_key, section_id)
    except Exception as e:  # noqa: BLE001 — see docstring
        logger.warning(
            f"Could not update the draft of {test_set_id}/{object_key}#{section_id}: {e}"
        )


def _label_job_to_write(test_set_id, object_key):
    """The labeling job that is still to write ``object_key``'s labels, or None.

    Returns ``(job, harvest_failed)``: ``harvest_failed`` is True when the job's
    harvest raised, so the refusal can say so rather than describe a broken harvest
    as progress. The exception itself is only logged: it can carry account and
    resource names, and a ValueError's message reaches the caller.

    A job counts while it is in flight, names the document (a job with no
    ``objectKeys`` covered the whole set) and has neither written nor given up on
    it. The job is harvested first, so a run that has finished but that nobody has
    polled since does not count. A job past :data:`STALE_LABEL_JOB_HOURS` does not
    count either: the harvest gives up on its missing documents at that age, and a
    job stuck in flight must not block the document for good.

    Every job shares one harvest budget, the queue's, so the save still answers
    inside the dispatcher's timeout however many jobs are in flight; a job the
    budget did not reach to the end stays in flight and the save is refused, which
    the refusal's wording allows for: each try harvests further.
    """
    deadline = time.monotonic() + QUEUE_HARVEST_TIME_BUDGET_SECONDS
    for job in reversed(_label_jobs(test_set_id)):
        if job.get("status") in ("COMPLETED", "FAILED"):
            continue
        keys = job.get("objectKeys") or []
        if keys and object_key not in keys:
            continue
        if _label_job_is_stale(job):
            continue
        error = None
        try:
            job = _harvest_label_job(job, deadline=deadline)
        except _LabelJobGone:
            continue  # deleted by a label reset: it will write nothing
        except Exception as e:  # noqa: BLE001 — judged on the stored state instead
            logger.warning(
                f"Could not advance labeling job {job.get('jobId')} before "
                f"re-grouping {object_key}: {e}"
            )
            error = True
        if job.get("status") in ("COMPLETED", "FAILED"):
            continue
        if object_key in (job.get("harvestedFiles") or []) or object_key in (
            job.get("failedFiles") or []
        ):
            continue
        return job, error
    return None, None


def _single_section_keys_for_forced_class(test_set_bucket, test_set_id, object_key):
    """A document's baseline section keys, refusing a document with more than one.

    A forced class is a statement about the whole document. The pipeline applies it
    to every page and builds ONE section over all of them
    (``apply_forced_document_class``), the up-front stamp in
    ``reextract_test_set_document`` touches every section, and the harvest prunes
    the machine-draft sections the run no longer produces. On a packet that turns
    one section's correction into a rewrite of every section's class and then a
    collapse of the grouping (#1672). A document with one section, or none yet, is
    the case forcing was built for.
    """
    keys = _baseline_section_keys(test_set_bucket, test_set_id, object_key)
    if len(keys) > 1:
        raise ValueError(
            f"'{object_key}' has {len(keys)} sections. Changing the class for the "
            f"whole document would merge all {len(keys)} sections into one and "
            "discard their ground truth; pass sectionId to re-extract a single "
            "section instead."
        )
    return keys


def _baseline_section_keys(test_set_bucket, test_set_id, object_key):
    """The ``result.json`` key of every section in a document's baseline."""
    prefix = f"{test_set_id}/baseline/{object_key}/sections/"
    paginator = s3_client.get_paginator("list_objects_v2")
    keys = []
    for page in paginator.paginate(Bucket=test_set_bucket, Prefix=prefix):
        keys.extend(
            obj["Key"]
            for obj in page.get("Contents", [])
            if obj["Key"].endswith("/result.json")
        )
    return keys


def _set_baseline_document_class(
    test_set_bucket, test_set_id, object_key, class_type, keys, *, editor
):
    """Stamp a corrected class onto every section of a document's baseline.

    Written before the run so the extraction uses it, and written even for sections
    the run will overwrite, so a failed run still records the correction. Its only
    caller, ``reextract_test_set_document``, refuses a document with more than one
    section first, because a class stamped on every section of a packet is a
    corruption rather than a correction.

    A ``reviewed-human`` section is demoted to ``draft-machine`` — the only place a
    reviewed label is downgraded. The harvest refuses to overwrite reviewed labels,
    so otherwise a re-extract would report success and leave the wrong-class fields
    in place; requesting it after a class correction asserts the labels are wrong.

    A baseline with no ``labelSource`` is authored ground truth and is never
    demoted: nothing predicted it, so there is nothing to correct and overwriting it
    would replace authoritative data with a machine guess. The class correction
    still lands, but the label keeps its provenance and the harvest skips it. That
    makes this write the re-extract's last word on such a section, so it also drops
    :data:`EXTRACTED_AS_CLASS_KEY`: no write-back will. A draft or reviewed section
    keeps it until the write-back replaces its fields, so a run that never finishes
    still says they reflect the previous class.

    A section whose class changes, or which is demoted, gets an ``_editHistory`` entry
    naming ``editor`` (source ``test-set-reextract``), so the trail shows who replaced
    a reviewed label and when. The harvest that writes the run's labels back keeps the
    stored trail, so the entry outlives the write-back.
    """
    prefix = f"{test_set_id}/baseline/{object_key}/sections/"
    demoted = 0
    for key in keys:
        try:
            body = s3_client.get_object(Bucket=test_set_bucket, Key=key)["Body"].read()
            result = json.loads(body)
        except Exception as e:  # noqa: BLE001 — one unreadable section must not block
            logger.warning(f"Could not read baseline section {key} to set class: {e}")
            continue
        doc_class = result.get("document_class")
        if not isinstance(doc_class, dict):
            doc_class = {}
        previous_class = doc_class.get("type")
        doc_class["type"] = class_type
        result["document_class"] = doc_class
        was_reviewed = result.get("labelSource") == LABEL_SOURCE_HUMAN
        if was_reviewed:
            result["labelSource"] = LABEL_SOURCE_DRAFT
            demoted += 1
        elif result.get("labelSource") != LABEL_SOURCE_DRAFT:
            result.pop(EXTRACTED_AS_CLASS_KEY, None)
            section_id = key[len(prefix) :].split("/")[0]
            _clear_draft_extracted_as(test_set_id, object_key, section_id)
        if was_reviewed or previous_class != class_type:
            append_edit_history(result, result, editor, "test-set-reextract")
        s3_client.put_object(
            Bucket=test_set_bucket,
            Key=key,
            Body=json.dumps(result, indent=2).encode("utf-8"),
            ContentType="application/json",
        )
    logger.info(
        f"Set class '{class_type}' on {len(keys)} baseline section(s) of {prefix}; "
        f"demoted {demoted} reviewed label(s) so the harvest can replace them"
    )


def _label_job_to_result(item):
    return {
        "jobId": item.get("jobId"),
        "testSetId": item.get("testSetId"),
        "status": item.get("status"),
        "total": int(item.get("total", 0) or 0),
        "labeled": int(item.get("labeled", 0) or 0),
        "configVersion": item.get("configVersion"),
        "error": item.get("error"),
        "createdAt": item.get("createdAt"),
        "completedAt": item.get("completedAt"),
        "skippedAlreadyLabeled": int(item.get("skippedAlreadyLabeled", 0) or 0),
        "failedDocuments": len(item.get("failedFiles") or []),
    }


def get_draft_label_job(args):
    """Poll a labeling job, harvesting any newly-finished documents.

    Test-run completion is poll-based (the results resolver recounts doc items on
    read), so there is no completion event to hook; progress is computed by
    harvesting on read, which is idempotent.
    """
    test_set_id = args["testSetId"]
    job_id = args["jobId"]

    key = {"PK": f"testset#{test_set_id}", "SK": _label_job_sk(job_id)}
    job = db_client.get_item(key)
    if not job:
        raise ResourceNotFound(f"Labeling job '{job_id}' not found")

    if job.get("status") in ("COMPLETED", "FAILED"):
        return _label_job_to_result(job)

    try:
        harvested = _harvest_label_job(
            job, deadline=time.monotonic() + HARVEST_TIME_BUDGET_SECONDS
        )
    except DynamoDBError as e:
        if e.error_code != "ConditionalCheckFailedException":
            raise
        # The harvest refused to write blind after losing its merge budget, which
        # is the right call there and the wrong answer here. This is the progress
        # poll the UI drives on a timer, so propagating would turn a condition
        # that heals itself into a visible error on a read: the writer that won
        # every round has its progress in the row, this pass's S3 work is
        # idempotent, and the next poll is five seconds away. Report what is
        # stored instead. The queue-side caller already treats a failed harvest
        # this way; this makes the read side match it, narrowly -- any other
        # failure still propagates.
        #
        # ⚠️ One rejection this cannot tell apart from that one is a condition that
        # will never hold again, and absorbing it reports a stalled job as live
        # progress on every poll with nothing raised. The condition and the shape of
        # row that does it are written out at the condition itself; the two comments
        # only describe the problem together. Logged at INFO for that reason: a run
        # of these lines on one job id is the signal.
        logger.info(
            f"Draft labeling job {job_id}: another harvest held the write for "
            "every attempt; reporting the stored state and leaving the rest to "
            "the next poll"
        )
        harvested = db_client.get_item(key) or job

    return _label_job_to_result(harvested)


# ---------------------------------------------------------------------------
# Review-effort estimator: "how many documents must a human review to reach a
# target accuracy?" Reads the measured confidence→accuracy curve for this test set
# (see idp_common.evaluation.confidence_curve) and the set's per-document
# confidences, returning review depth, implied cutoff, effort, audit sample and how
# far the numbers can be trusted.
# ---------------------------------------------------------------------------


def _store_queue_counts(test_set_id, reviewed_count):
    """Keep the set's reviewed-document count on its metadata item.

    getTestSets returns it, so Human Review › Queues shows each set's pending and
    total documents without ranking every set. completeSectionReview adds to it as
    documents become fully reviewed; this full count corrects any drift. Best-effort.
    """
    try:
        db_client.update_item(
            key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            update_expression="SET QueueReviewedDocs = :r, QueueCountsAt = :at",
            expression_attribute_values={
                ":r": int(reviewed_count),
                ":at": datetime.utcnow().isoformat() + "Z",
            },
            return_values="NONE",
        )
    except Exception as e:  # noqa: BLE001 — the queue itself must still be served
        logger.warning(f"Could not store queue counts for {test_set_id}: {e}")


def _doc_store():
    """Test Studio document summaries and assignments (HITLTable)."""
    return TestSetDocStore(
        boto3.resource("dynamodb").Table(os.environ["HITL_TABLE_NAME"])
    )


_test_set_labels = None


def _labels():
    """The one Test Studio label writer (reviewed labels and drafts), built once."""
    global _test_set_labels
    if _test_set_labels is None:
        _test_set_labels = TestSetLabels(
            s3_client,
            os.environ["TEST_SET_BUCKET"],
            doc_table=_doc_store().table,
            curve_table=_get_tracking_table(),
        )
    return _test_set_labels


def _caller_editor(event):
    """The caller, from the verified token, as the label writer records them."""
    email = (caller_email(event) or "").lower()
    return LabelEditor(name=email or "unknown", email=email)


def _has_review_copy(test_set_id, object_key):
    """Whether the document has a review copy (a pipeline copy draft labeling
    produced), the same lookup getAnnotationQueue uses for ``reviewObjectKey``."""
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"}) or {}
    state = _claim_state_for_documents(test_set_id, meta, [{"objectKey": object_key}])
    return bool((state.get(object_key) or {}).get("exists"))


def _assert_author_may_edit(event, args):
    """An Author edits authored ground truth only.

    A document with a review copy is completed through completeSectionReview, which
    excludes Authors, so every other write to its labels is refused to them too: the
    draft (an Author could save edits no Author can apply), the section save, the page
    grouping and class save, and the re-extract after a class correction, which
    replaces the reviewed field values. Called by every operation in
    ``GROUND_TRUTH_WRITE_FIELDS``, and by ``generateDraftLabels`` for the one document
    a forced ``documentClass`` names, which is that re-extract.
    """
    if not _caller_in_groups(event, ("Author",)) or _caller_in_groups(
        event, ("Admin", "Annotator")
    ):
        return
    if _has_review_copy(args.get("testSetId") or "", args.get("objectKey") or ""):
        logger.warning("Denied: an Author may not edit a document with a review copy")
        raise ResourceAccessDenied(
            "Unauthorized: an Author edits authored ground truth only; this document "
            "has a review copy"
        )


def _forget_documents(args):
    """Drop removed documents from the queue now, rather than at the next summary
    build, and recount the queue. Never raises: the documents are already gone."""
    test_set_id = args["testSetId"]
    try:
        store = _doc_store()
        store.delete(test_set_id, args.get("fileNames") or [])
        store_assigned_count(_get_tracking_table(), store, test_set_id)
    except Exception as e:  # noqa: BLE001 — the next summary build catches up
        logger.warning(f"Could not drop removed documents of {test_set_id}: {e}")


def _is_admin(event):
    return _caller_in_groups(event, ("Admin",))


# Copies in flight: the file copier summarizes the set itself when it finishes.
_COPYING_STATUSES = ("COPYING", "UPDATING", "QUEUED", "PROCESSING")


def _ensure_summaries(test_set_id, meta):
    """``(status, count)`` of the set's summaries, requesting a background build
    (TestSetFileCopierFunction) when they are missing and no copy is in flight.

    Never reads the labels here: that is what made queue pages slow.
    """
    if meta.get("SummaryVersion") == SUMMARY_VERSION:
        return SUMMARY_READY, _as_int(meta.get("SummaryCount"))
    if meta.get("status") not in _COPYING_STATUSES:
        request_summaries(
            _get_tracking_table(),
            boto3.client("sqs"),
            os.environ["TEST_SET_COPY_QUEUE_URL"],
            test_set_id,
        )
    return SUMMARY_BUILDING, _as_int(meta.get("SummaryCount"))


def _invalidate_summaries(test_set_id):
    """Documents are being copied in: the copier rebuilds the summaries when done."""
    try:
        db_client.update_item(
            key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            update_expression="REMOVE SummaryVersion",
            return_values="NONE",
        )
    except Exception as e:  # noqa: BLE001 — the next read requests a build anyway
        logger.warning(f"Could not invalidate summaries of {test_set_id}: {e}")


def _refresh_summary(test_set_id, object_key):
    """Rewrite one document's summary after its labels changed (its sections only)."""
    if not test_set_id or not object_key:
        return
    try:
        doc = summarize_document(
            s3_client, os.environ["TEST_SET_BUCKET"], test_set_id, object_key
        )
        _doc_store().upsert_summary(test_set_id, doc)
    except Exception as e:  # noqa: BLE001 — a full rebuild corrects it
        logger.warning(f"Could not refresh summary of {test_set_id}/{object_key}: {e}")
        _rebuild_summaries_later(test_set_id)


def _rebuild_summaries_later(test_set_id):
    """Labels of the whole set changed: rebuild every summary in the background."""
    request_summaries(
        _get_tracking_table(),
        boto3.client("sqs"),
        os.environ["TEST_SET_COPY_QUEUE_URL"],
        test_set_id,
    )


def _labels_changed(args, result, *, copying=False):
    """A writer changed the labels or documents of a whole set.

    ``copying``: documents are being copied in, and the copier rebuilds the
    summaries when it finishes; otherwise the rebuild is requested now.
    """
    input_data = args.get("input", args) if isinstance(args, dict) else {}
    test_set_id = input_data.get("testSetId") or input_data.get("id")
    if test_set_id:
        if copying:
            _invalidate_summaries(test_set_id)
        else:
            _rebuild_summaries_later(test_set_id)
    return result


def _drop_summaries(test_set_id):
    try:
        _doc_store().delete_set(test_set_id)
    except Exception as e:  # noqa: BLE001 — orphans are harmless; the set is gone
        logger.warning(f"Could not delete summaries of {test_set_id}: {e}")


def _assert_assignee(event, input_data):
    """An Annotator saves only documents an Admin assigned to them."""
    if _caller_in_groups(event, ("Admin", "Author")):
        return
    try:
        _doc_store().assert_assignee(
            input_data.get("testSetId") or "",
            input_data.get("objectKey") or "",
            caller_email(event) or "",
        )
    except ValueError as e:
        raise ValueError(str(e)) from None


def _grant_test_set_to_annotator(email, test_set_id, meta=None):
    """An Annotator assigned a document of a set may open that set.

    The assignee must be in the Cognito Annotator group (the source of truth, as for
    production items) and listed on the set's queue. Adds the set to their ``allowedTestSets`` on every UsersTable record for
    the email, creating the record when the user was added in Cognito directly and
    has none yet. Raises ValueError with the reason when the user can't be assigned.
    """
    pool = os.environ.get("USER_POOL_ID", "")
    if not pool:
        raise ValueError("The user pool is not configured")
    account = cognito_account(pool, email)
    if not account or ANNOTATOR_GROUP not in account["groups"]:
        raise ValueError("ASSIGNEE_NOT_ELIGIBLE: the user isn't in the Annotator group")
    if email not in _queue_annotators(meta):
        raise ValueError(
            "ASSIGNEE_NOT_ELIGIBLE: the Annotator isn't listed on this queue"
        )
    _grant_allowed_test_set(email, test_set_id, account)


def _queue_annotators(meta):
    """The Annotators (lower-case emails) listed on a test set's queue."""
    return [str(e).lower() for e in ((meta or {}).get("QueueEligibleAnnotators") or [])]


def _grant_allowed_test_set(email, test_set_id, account):
    """Add the set to every UsersTable record for the Annotator (creating one only
    when they have none).

    ``email`` is the lowercased assignee; ``EmailIndex`` matches the stored address
    exactly, and User Management stores it as typed. So the rows are looked up by
    the address as Cognito stores it as well as by the lowercased one, then by the
    account's ``sub``, before a new row is written — a mixed-case user keeps the
    row (and the scope) they have rather than gaining a second, unscoped one.
    """
    table_name = os.environ.get("USERS_TABLE_NAME", "")
    if not table_name:
        raise ValueError("The users table is not configured")
    from boto3.dynamodb.conditions import Key

    table = boto3.resource("dynamodb").Table(table_name)
    stored_email = str(account.get("email") or "").strip()
    rows = {}
    for address in dict.fromkeys(a for a in (stored_email, email) if a):
        for item in (
            table.query(
                IndexName="EmailIndex", KeyConditionExpression=Key("email").eq(address)
            ).get("Items")
            or []
        ):
            rows[(item["PK"], item["SK"])] = item
    users = list(rows.values())
    if not users and account.get("sub"):
        row = find_user_row(table, email="", cognito_sub=account["sub"])
        users = [row] if row else []
    if not users:
        users = [_create_user_record(table, stored_email or email, account)]
    changed = False
    for user in users:
        allowed = [str(t) for t in (user.get("allowedTestSets") or [])]
        if test_set_id not in allowed:
            table.update_item(
                Key={"PK": user["PK"], "SK": user["SK"]},
                UpdateExpression="SET allowedTestSets = :a",
                ExpressionAttributeValues={":a": allowed + [test_set_id]},
            )
            changed = True
    if changed:
        clear_scope_cache()


def _create_user_record(table, email, account):
    """The UsersTable record of a user who exists only in Cognito.

    The same row User Management's Cognito sync writes (persona from the groups, the
    Cognito ``sub`` recorded, no scope pointer), marked ``source: cognito`` so the
    user-sync stream does not create the Cognito account again. The next User
    Management listing matches it by ``sub`` and leaves it alone.
    """
    user_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    row = {
        **user_row_key(user_id),
        "userId": user_id,
        "email": email,
        "persona": persona_for_groups(account["groups"]),
        "status": "active",
        "source": COGNITO_SOURCE,
        "createdAt": account.get("created_at") or now,
        "updatedAt": now,
    }
    if account.get("sub"):
        row["cognitoSub"] = account["sub"]
    table.put_item(Item=row, ConditionExpression="attribute_not_exists(PK)")
    logger.info(f"Created the User Management record of Cognito user {email}")
    return row


def test_set_assignment(field_name, args, event):
    """Admin: assign test-set documents to an Annotator, or unassign them.

    Annotators never claim documents themselves. An assignment lasts until the
    document is fully reviewed or an Admin unassigns it; the set's time limit only
    schedules a reminder.
    """
    test_set_id = args.get("testSetId") or ""
    object_keys = [str(k) for k in (args.get("objectKeys") or []) if k]
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not object_keys or len(object_keys) > 200:
        raise ValueError("objectKeys must list 1-200 documents")
    for key in object_keys:
        if ".." in key or key.startswith("/"):
            raise ValueError("Invalid object key")
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")
    store = _doc_store()
    # A set still being summarized in the background: summarize just these.
    for key in object_keys:
        if store.get(test_set_id, key) is None:
            _refresh_summary(test_set_id, key)
    caller = (caller_email(event) or "").lower()
    changed = []
    if field_name == "assignTestSetDocuments":
        email = str(args.get("assigneeEmail") or "").strip().lower()
        if "@" not in email:
            raise ValueError("assigneeEmail must be an email address")
        _grant_test_set_to_annotator(email, test_set_id, meta)
        minutes = time_limit_minutes(meta)
        for key in object_keys:
            former = store.get(test_set_id, key)
            doc = store.assign(
                test_set_id, key, email, assigned_by=caller, time_limit=minutes
            )
            if former and former.get("assignedTo") and former["assignedTo"] != email:
                notify_unassigned(former)
            notify_assigned(doc, caller)
            changed.append(doc)
    else:
        for key in object_keys:
            former = store.unassign(test_set_id, key)
            if former:
                notify_unassigned(former)
                changed.append(store.get(test_set_id, key) or former)
    store_assigned_count(_get_tracking_table(), store, test_set_id)
    logger.info(
        f"{field_name} {test_set_id}: {len(changed)} of {len(object_keys)} by {caller}"
    )
    return [
        {
            "testSetId": d["testSetId"],
            "objectKey": d["objectKey"],
            "assignedTo": d.get("assignedTo"),
            "assignedAt": d.get("assignedAt"),
        }
        for d in changed
    ]


def list_my_test_set_tasks(event):
    """The Test Studio documents assigned to the caller, across every set (one Query).

    Only sets the caller may still open: an assignment outlives the Annotator's
    ``allowedTestSets`` scope (an Admin can narrow it without unassigning), and
    the rows carry the document's name and classes, so a set the caller lost
    access to is left out rather than listed.
    """
    caller = (caller_email(event) or "").lower()
    if not caller:
        return []
    access = {}
    tasks = []
    for d in _doc_store().assigned_to(caller):
        test_set_id = d["testSetId"]
        if test_set_id not in access:
            try:
                _assert_set_access(event, test_set_id)
                access[test_set_id] = True
            except TestSetAccessDenied:
                access[test_set_id] = False
        if not access[test_set_id]:
            continue
        tasks.append(
            {
                "testSetId": test_set_id,
                "objectKey": d["objectKey"],
                "assignedTo": d.get("assignedTo"),
                "assignedAt": d.get("assignedAt"),
                "labelSource": d.get("labelSource"),
                "alertCount": d.get("alertCount"),
                "documentClasses": d.get("documentClasses") or [],
            }
        )
    return tasks


def get_annotation_queue(args, event=None):
    """The worst-first annotation queue for one test set.

    Documents are ordered worst-first, so each review removes the most expected
    error, and carry claim state so several annotators can work one set in parallel.
    Documents claimed by someone else or already reviewed drop out of everyone
    else's "next in queue"; exclusivity itself is enforced by ``claimReview``, which
    this query only reflects.

    Access is scoped server-side to the caller's ``allowedTestSets``, so a shared
    queue link is a navigation aid and not a credential.
    """
    test_set_id = args["testSetId"]
    limit = max(1, min(int(args.get("limit") or 50), 200))
    include_completed = bool(args.get("includeCompleted"))
    # objectKey opens one document's workspace, the only path here that reads labels
    # from S3; mineOnly keeps the caller's own assignments.
    only_object_key = args.get("objectKey") or None
    mine_only = bool(args.get("mineOnly"))

    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if only_object_key and (".." in only_object_key or only_object_key.startswith("/")):
        raise ValueError("Invalid object key")

    # Scope check precedes any read, so an unauthorized caller cannot even learn
    # whether the set exists.
    _assert_set_access(event, test_set_id)

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    deadline = time.monotonic() + SAMPLING_TIME_BUDGET_SECONDS
    label_job = _harvest_active_label_job(test_set_id, meta)
    summary_status, summary_count = _ensure_summaries(test_set_id, meta)

    caller = (caller_email(event) or "").lower()
    store = _doc_store()
    if only_object_key:
        # One document's workspace: its labels and sections from S3 (the editor
        # needs them), which also refreshes its summary.
        documents = (
            get_test_set_documents(
                {"testSetId": test_set_id, "objectKey": only_object_key, "limit": 1},
                deadline=deadline,
            ).get("documents")
            or []
        )
        summaries = {}
        for doc in documents:
            store.upsert_summary(test_set_id, doc)
            summaries[doc["objectKey"]] = store.get(test_set_id, doc["objectKey"]) or {}
    else:
        # The queue: one Query of the set's document summaries in DynamoDB. They
        # are built in the background by the test-set file copier, and kept current
        # per document by every label writer; this request never reads the labels.
        job_active = bool(label_job) and (label_job or {}).get("status") not in (
            "COMPLETED",
            "FAILED",
        )
        if job_active:
            # Labels are being copied in: those documents are re-summarized as they
            # are harvested (_write_draft_labels_for_doc); nothing to rebuild here.
            pass
        documents = store.list(test_set_id)
        if mine_only:
            documents = [d for d in documents if d.get("assignedTo") == caller]
        summaries = {d["objectKey"]: d for d in documents}
    claims = _claim_state_for_documents(test_set_id, meta, documents)
    # Review operations (claimReview / completeSectionReview) key on the pipeline
    # copy of a document, "{runId}/{filename}", not the test-set key. It is returned
    # so no client has to reconstruct that backend key layout.
    # Per document, not one pointer for the set: see _run_id_by_object_key.
    per_doc_run, default_run = _run_id_by_object_key(test_set_id, meta)
    entries = []
    for doc in documents:
        state = claims.get(doc["objectKey"], {})
        owner = (summaries.get(doc["objectKey"]) or {}).get("assignedTo") or ""
        status = state.get("status") or ""
        reviewed = doc.get("labelSource") == LABEL_SOURCE_HUMAN or status in LEGACY_DONE
        # Skipped: the task was completed without a review.
        skipped = not reviewed and bool(
            doc.get("skipped") or (summaries.get(doc["objectKey"]) or {}).get("skipped")
        )
        claimed_by_other = bool(owner) and owner != caller
        # A pipeline copy exists only for documents the labeling run processed, and
        # draft labeling skips documents that already have ground truth. Offering a
        # review key without one yields "Document <runId>/<file> not found".
        doc_run = per_doc_run.get(doc["objectKey"]) or default_run
        has_pipeline_copy = bool(doc_run) and state.get("exists", False)
        entries.append(
            {
                "objectKey": doc["objectKey"],
                "inputKey": doc["inputKey"],
                "reviewObjectKey": (
                    f"{doc_run}/{doc['objectKey']}" if has_pipeline_copy else None
                ),
                "minConfidence": doc.get("minConfidence"),
                "confidenceThreshold": doc.get("confidenceThreshold"),
                "alertCount": doc.get("alertCount"),
                "fieldCount": doc.get("fieldCount"),
                "labelSource": doc.get("labelSource"),
                # So a reviewer can see what each document was classified as
                # without opening it. A wrong class is not visible any other way
                # from the queue: extraction under the wrong schema can be
                # confidently wrong, so the row's confidence and alert count look
                # entirely normal.
                "documentClasses": doc.get("documentClasses") or [],
                "sectionCount": len(doc.get("sections") or []),
                "sections": doc.get("sections") or [],
                # The assignee; claimedBy/claimedByMe carry the same for older clients.
                "assignedTo": owner or None,
                "assignedAt": (summaries.get(doc["objectKey"]) or {}).get("assignedAt"),
                # Sections already reviewed; some but not all means in progress.
                "reviewedSections": doc.get("reviewedSections")
                or (summaries.get(doc["objectKey"]) or {}).get("reviewedSections")
                or 0,
                "claimedBy": owner or None,
                "claimedByMe": bool(owner) and owner == caller,
                "leaseExpiresAt": None,
                "reviewStatus": status or None,
                "reviewed": reviewed,
                "skipped": skipped,
                # Saved, unreviewed section drafts, which the editor opens with.
                "draftSections": [
                    SectionDraft(**d).view(os.environ["TEST_SET_BUCKET"])
                    for d in (
                        (summaries.get(doc["objectKey"]) or {}).get("sectionDrafts")
                        or doc.get("sectionDrafts")
                        or []
                    )
                ],
                # Admins assign work; an unassigned document can be assigned.
                "available": not claimed_by_other,
            }
        )

    def sort_key(entry):
        """Most-alerts-first. Unlabeled sorts first, authored ground truth last.

        Ranked by alert count rather than the single lowest score, since eight weak
        fields is more review work than one weak field at a lower confidence;
        minConfidence breaks ties.

        A missing confidence means two different things, so the two must not share a
        sentinel: an unlabeled document has had nothing attempted and needs the most
        attention, while authored ground truth was never predicted and needs the
        least.
        """
        confidence = entry["minConfidence"]
        if confidence is not None:
            # Negated so more alerts sort earlier while confidence still sorts
            # ascending within a tie.
            return (0, -(entry["alertCount"] or 0), confidence, entry["objectKey"])
        if entry["labelSource"] in (None, LABEL_SOURCE_DRAFT):
            return (-1, 0, 0.0, entry["objectKey"])
        return (1, 0, 0.0, entry["objectKey"])

    entries.sort(key=sort_key)

    reviewed_count = sum(1 for e in entries if e["reviewed"])
    completed_count = sum(1 for e in entries if e["reviewed"] or e["skipped"])
    inspected = len(entries)
    # The set's real size, not the summaries listed: while a build is still running
    # only some documents have one, so counting them would claim "0 remaining" while
    # most of the set was untouched.
    total = int(meta.get("fileCount", 0) or 0) or inspected
    # Authored ground truth counts toward totalDocs but has no pipeline copy to
    # claim, so a mixed set cannot reach 100% here. Excluding it instead would report
    # an uploaded set as fully annotated, which
    # test_uploaded_ground_truth_is_not_counted_as_review_work forbids.
    # A lookup by objectKey is the annotation screen opening one document, not a
    # "next in queue" list, so a completed document is returned with its state.
    # Filtering it out made a reviewed document read as "not in the test set".
    queue = [
        e
        for e in entries
        if include_completed or only_object_key or not (e["reviewed"] or e["skipped"])
    ]

    # The open transition, so the workspace does not have to call the mutation to discover
    # one — that call snapshots, and probing with it would open a transition just by
    # visiting the page. Bound once: `_as_int` is Optional, so calling it twice leaves the
    # type checker unable to see that the subtraction is guarded.
    draft_version = _as_int(meta.get("draftVersion")) or None

    result = {
        "testSetId": test_set_id,
        "name": meta.get("name"),
        # The profile the set declares, so the editor can offer its classes.
        "configVersion": meta.get("configVersion") or None,
        "claimLeaseMinutes": time_limit_minutes(meta),
        # What a Release may give as its reason (releaseTestSetDocument).
        "releaseReasons": _release_reasons(meta),
        # BUILDING while the background build of the set's summaries runs; the
        # documents listed so far are returned meanwhile.
        "summaryStatus": summary_status,
        "summaryCount": summary_count,
        "totalDocs": total,
        "inspectedDocs": inspected,
        "reviewedDocs": reviewed_count,
        "completedDocs": completed_count,
        "draftVersion": draft_version,
        "baseVersion": draft_version - 1 if draft_version else None,
        # Documents with no summary yet are unreviewed, so they count here.
        "remainingDocs": max(0, total - completed_count),
        "claimedByOthers": sum(
            1
            for e in entries
            if not (e["reviewed"] or e["skipped"])
            and e["claimedBy"]
            and not e["claimedByMe"]
        ),
        "documents": queue[:limit],
        # The next document this caller can open; None when their queue is drained.
        "nextObjectKey": next(
            (
                e["objectKey"]
                for e in queue
                if e["available"] and not (e["reviewed"] or e["skipped"])
            ),
            None,
        ),
        "labelJobStatus": (label_job or {}).get("status"),
        "labelJobLabeled": _as_int((label_job or {}).get("labeled")),
        "labelJobTotal": _as_int((label_job or {}).get("total")),
    }
    if not only_object_key and not mine_only:
        _store_queue_counts(test_set_id, reviewed_count)
    logger.info(
        f"getAnnotationQueue({test_set_id}) for {caller or 'service'}: "
        f"{result['remainingDocs']}/{total} remaining "
        f"({inspected} inspected), "
        f"{result['claimedByOthers']} claimed by others"
    )
    return result


def _claim_state_for_documents(test_set_id, meta, documents):
    """Map objectKey → claim/review state from the HITL document records.

    Review happens against the pipeline copy of a document
    (``doc#{testRunId}/{filename}``), not the test-set copy, so the run prefix comes
    from the set's most recent labeling run. Without one, nothing is claimed and
    every document reads as available.
    """
    # The set pointer is the fallback for sets labeled before per-run resolution.
    per_doc_run, default_run = _run_id_by_object_key(test_set_id, meta)
    if not per_doc_run and not default_run:
        return {}

    state = {}

    # BatchGetItem rather than a GetItem per document; batches cap at 100 keys.
    # Each document is keyed by the run that produced ITS copy, so a re-extracted
    # document and its neighbours resolve independently.
    keys_by_pk = {}
    for doc in documents:
        run = per_doc_run.get(doc["objectKey"]) or default_run
        if run:
            keys_by_pk[f"doc#{run}/{doc['objectKey']}"] = doc["objectKey"]
    if not keys_by_pk:
        return {}
    all_keys = list(keys_by_pk)
    for start in range(0, len(all_keys), 100):
        batch = [{"PK": pk, "SK": "none"} for pk in all_keys[start : start + 100]]
        try:
            # UnprocessedKeys is normal under throttling. The helper retries them
            # with backoff and raises if any remain; the rows it did read are
            # still used, so only the documents left unread lose their state.
            try:
                rows = db_client.batch_get_items(batch)
            except DynamoDBUnprocessedKeysError as e:
                logger.warning(
                    f"Could not read claim state for every document in a batch "
                    f"of {len(batch)}: {e}"
                )
                rows = e.items
            for item in rows:
                object_key = keys_by_pk.get(item.get("PK", ""))
                if not object_key:
                    continue
                state[object_key] = {
                    "owner": item.get("HITLReviewOwner") or "",
                    "status": item.get("HITLStatus") or "",
                    # The item's presence proves the run processed this
                    # document, which is a precondition for claiming it.
                    "exists": True,
                }
        except Exception as e:  # noqa: BLE001 — a missing claim is not an error
            logger.warning(
                f"Could not read claim state for {len(batch)} document(s): {e}"
            )
    return state


def _resolve_set_fingerprint(test_set_id, meta, config_version):
    """The confidence fingerprint of the revision family that drafted a set's
    labels under ``config_version`` (#698), read from the ``labeljob#`` items'
    run records, which the test runner stamps with ``ConfidenceFingerprint``.

    Returns ``(fingerprint, source)``: ``("<fp>", "drafting-run")`` when every
    drafting run of that profile carries the same one; ``(None, "mixed-revisions")``
    when they disagree; ``(None, "partial")`` when some carry one and some carry
    none (runs recorded before the stamp existed beside a later re-extract — the
    labels those older runs drafted can only ever have fed the pooled curve, so a
    missing fingerprint reads as UNKNOWN, never as "the same"); ``(None, None)``
    when no run carries one. In every case but the first the profile's pooled
    curve is the honest read, and the caller reports which case it was.
    """
    if not config_version:
        return None, None
    tracking = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])

    def _run_fingerprint(run_id):
        if not run_id:
            return None
        run = (
            tracking.get_item(Key={"PK": f"testrun#{run_id}", "SK": "metadata"}).get(
                "Item"
            )
            or {}
        )
        if run.get("ConfigVersion") != config_version:
            return None  # another profile's run
        # "" = this profile's run but recorded before the stamp existed
        return (
            str(run["ConfidenceFingerprint"])
            if run.get("ConfidenceFingerprint")
            else ""
        )

    fingerprints = set()
    unstamped = 0
    try:
        for run_id in _drafting_run_ids(test_set_id, meta):
            fingerprint = _run_fingerprint(run_id)
            if fingerprint is None:
                continue
            if fingerprint:
                fingerprints.add(fingerprint)
            else:
                unstamped += 1
    except Exception as e:  # noqa: BLE001 — the pooled curve is a safe fallback
        logger.warning(f"Could not read labeling runs for {test_set_id}: {e}")
    if fingerprints and unstamped:
        # The labels those older runs drafted can only ever have fed the pooled
        # curve; a missing fingerprint reads as UNKNOWN, never as "the same".
        logger.info(
            f"Test set {test_set_id}: {unstamped} drafting run(s) of '{config_version}' "
            "predate the confidence fingerprint; serving the pooled curve"
        )
        return None, "partial"
    if len(fingerprints) == 1:
        return fingerprints.pop(), "drafting-run"
    if len(fingerprints) > 1:
        logger.info(
            f"Test set {test_set_id} was drafted under several revisions of "
            f"'{config_version}' ({sorted(fingerprints)}); serving the pooled curve"
        )
        return None, "mixed-revisions"
    return None, None


def _resolve_set_config_version(test_set_id, meta, explicit=None):
    """The Configuration Profile a test set's labels were produced under.

    Returns ``(config_version, source)``. Tiers, in order:

    - ``"argument"`` — the caller passed one.
    - ``"test-set"`` — ``meta["configVersion"]``, the set's declared configuration.
      Written by the feature-platform set creators (confbench planner, synthetic
      data bootstrap) and already what the UI's class picker and test runner treat
      as the set's configuration; these sets have no labeling job.
    - ``"bound"`` — ``meta["boundConfigVersion"]``, designed for a binding flow
      that was never built (never written in the repo); kept for a stack that has
      it, harmless otherwise.
    - ``"drafting-run"`` — the configuration the set's draft-labeling job(s)
      resolved. Read from EVERY ``labeljob#`` item under the set (each names a
      test run whose record carries ``ConfigVersion``), not from the mutable
      ``labelJobId`` pointer alone: a one-document re-extract under another
      profile repoints that pointer, and the estimate would otherwise read a curve
      holding none of the set's review observations and call it the set's own.
      The run list is :func:`_drafting_run_ids`.
    - ``"mixed"`` with ``None`` — the labeling jobs disagree. The caller falls back
      to the set's aggregate curve and can say why.
    - ``None, None`` — nothing identifies a configuration (uploaded labels with no
      declared configuration, or a drafting run whose record is gone).

    One home for this so the review-effort estimate, re-extraction and version
    snapshots agree (#759). Before this the estimate read only
    ``boundConfigVersion``, so it always fell back to the set's aggregate curve.
    """
    if explicit:
        return explicit, "argument"
    if meta.get("configVersion"):
        return meta["configVersion"], "test-set"
    if meta.get("boundConfigVersion"):
        return meta["boundConfigVersion"], "bound"

    tracking = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])

    def _run_version(run_id):
        if not run_id:
            return None
        run = (
            tracking.get_item(Key={"PK": f"testrun#{run_id}", "SK": "metadata"}).get(
                "Item"
            )
            or {}
        )
        return run.get("ConfigVersion") or None

    versions = set()
    try:
        for run_id in _drafting_run_ids(test_set_id, meta):
            version = _run_version(run_id)
            if version:
                versions.add(version)
    except Exception as e:  # noqa: BLE001 — fall back to the pointer below
        logger.warning(f"Could not read labeling jobs for {test_set_id}: {e}")
    if len(versions) == 1:
        return versions.pop(), "drafting-run"
    if len(versions) > 1:
        logger.info(
            f"Test set {test_set_id} was drafted under several configurations "
            f"({sorted(versions)}); no single curve applies"
        )
        return None, "mixed"
    # The jobs could not be read, or no run they name has a record: the pointer is
    # the last thing that names a run.
    version = _run_version(meta.get("labelJobId"))
    if version:
        return version, "drafting-run"
    return None, None


def estimate_review_effort(args):
    """Server-side estimate for the "set up team annotation" flow.

    The estimate always reports its own trustworthiness (``estimateConfidence`` plus
    the calibration block): on a cold or miscalibrated set a bare docs-to-review
    number looks measured when it is a prior, and understates effort when confidence
    hides errors in the auto-accepted zone.
    """
    test_set_id = args["testSetId"]
    target_accuracy = float(args.get("targetAccuracy") or 99.0)
    config_version = args.get("configVersion")

    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not (0.0 < target_accuracy <= 100.0):
        raise ValueError("targetAccuracy must be between 0 and 100")

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    # Resolve the configuration whose confidence semantics produced these labels
    # (argument > bound field > the drafting run's resolved version), so the
    # per-configuration curve is read rather than the set-wide blend (#759).
    config_version, config_version_source = _resolve_set_config_version(
        test_set_id, meta, config_version
    )

    # ...and the revision family within it (#698): a model swap or assessment
    # change on the same profile changes what a confidence number means, so the
    # curve is read per fingerprint and falls back to the pooled profile curve.
    fingerprint, fingerprint_source = _resolve_set_fingerprint(
        test_set_id, meta, config_version
    )
    tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
    store = CurveStore(tracking_table)
    curve = store.get_curve(test_set_id, config_version, fingerprint)
    prior = store.get_global_prior()
    wanted = "revision" if fingerprint else "config"
    if config_version and curve.served_from != wanted:
        fallback = {
            "config": "the profile's curve pooled across its revisions",
            "aggregate": "the set's aggregate curve",
        }.get(
            # `served_from` is Optional on the dataclass; `get_curve` always sets
            # it, using "none" for the no-stored-curve case, which is the default
            # branch below.
            curve.served_from or "none",
            "no stored curve at all (the estimate leans on the global prior)",
        )
        logger.warning(
            f"estimateReviewEffort({test_set_id}): no curve stored for configuration "
            f"'{config_version}' ({config_version_source}"
            f"{', revision ' + fingerprint if fingerprint else ''}); "
            f"serving {fallback}"
        )

    (
        doc_confidences,
        fields_per_doc,
        pages_per_doc,
        ground_truth_docs,
        alerts_per_doc,
        inspected_docs,
        whole_set_inspected,
    ) = _collect_doc_confidences(test_set_id)

    # The set's real size, which may exceed the sample. Using the sample size as the
    # total understates the work, the effort and the audit pool by however far the
    # set exceeds MAX_DOCS_FOR_ESTIMATE. The stored counter can lag the set, and
    # the set holds at least what was just read, so it never sizes below that.
    #
    # When the listing was read to its end, what it found *is* the set, and the
    # stored counter is not consulted: it can also run ahead of the set (a count
    # supplied when the set was created, before the copy found what it matched), and
    # every total the estimate reports must be sized by the documents stored rather
    # than by a number nobody reconciled.
    if whole_set_inspected:
        set_size = inspected_docs
    else:
        set_size = max(int(meta.get("fileCount", 0) or 0), inspected_docs)
    total_docs = _reviewable_docs(set_size, inspected_docs, ground_truth_docs)
    sampled_docs = len(doc_confidences)

    # A sample is treated as representative and repeated across the whole set, so the
    # ordering the estimator walks stands for every real document. Repetition
    # preserves the distribution's shape, which is what the estimate depends on. It
    # is passed as a multiplicity per sampled confidence rather than as a list one
    # entry per document, so the estimate's work does not grow with the set: the
    # first total_docs entries of the sample repeated end to end, which is what
    # these counts describe, hold sample entry i this many times.
    doc_counts = None
    if doc_confidences and sampled_docs < total_docs:
        per_entry, extra = divmod(total_docs, sampled_docs)
        doc_counts = [per_entry + (1 if i < extra else 0) for i in range(sampled_docs)]
        logger.info(
            f"estimateReviewEffort({test_set_id}): extrapolating {sampled_docs} "
            f"sampled confidences across {total_docs} documents"
        )

    estimate = estimate_for_target(
        curve,
        target_accuracy,
        total_docs,
        doc_confidences=doc_confidences or None,
        prior=prior,
        fields_per_doc=fields_per_doc,
        pages_per_doc=pages_per_doc,
        alerts_per_doc=alerts_per_doc,
        doc_counts=doc_counts,
    )

    result = estimate.to_dict()
    result["testSetId"] = test_set_id
    result["targetAccuracy"] = target_accuracy
    result["configVersion"] = config_version
    result["configVersionSource"] = config_version_source
    result["confidenceFingerprint"] = fingerprint
    result["confidenceFingerprintSource"] = fingerprint_source
    # Which curve the numbers rest on. "revision" is the curve for this profile's
    # current confidence-relevant settings; "config" with a fingerprint present
    # means that revision family has no observations yet and the estimate is
    # pooling every revision of the profile; "aggregate" with a configVersion
    # present means the per-configuration curve is empty and the estimate is
    # blending every configuration this set was ever scored or reviewed under.
    result["curveSource"] = (
        "prior" if curve.served_from in (None, "none") else curve.served_from
    )
    result["reliabilityTable"] = curve.reliability_table(prior)
    # Surfaced so a caller can say how much of the set was actually inspected.
    result["sampledDocs"] = sampled_docs
    # What the reviewable size was scaled from. A sample with no reviewable
    # document scales to zero, which is a statement about the whole set only when
    # the sample read all of it; otherwise documents outside the sample were never
    # read and a caller must not report the set as fully labelled (#1479).
    result["inspectedDocs"] = inspected_docs
    result["setDocs"] = set_size
    # Whether the listing was read to its end. Decided by the listing rather than
    # by inspectedDocs against setDocs, because setDocs rests on a stored counter
    # that can be stale or absent, and a sample cut by the cap or the time budget
    # must never read as the whole set.
    result["wholeSetInspected"] = whole_set_inspected
    logger.info(
        f"estimateReviewEffort({test_set_id}, target={target_accuracy}): "
        f"{estimate.docs_to_review}/{total_docs} docs, "
        f"confidence={estimate.estimate_confidence.value}"
    )
    return result


def _reviewable_docs(set_size, inspected_docs, ground_truth_docs):
    """How many of ``set_size`` documents are reviewable work, from the sample.

    Ground truth is not reviewable work, so it comes off the total -- but it is
    counted over the inspected sample only, which MAX_DOCS_FOR_ESTIMATE caps. The
    sample's confidences are extrapolated across the whole set, so its ground-truth
    count has to be extrapolated the same way: the sample's reviewable fraction is
    applied to the set's size. Subtracting the raw count instead planned review for
    every uninspected document, so a 500-document set sampled as 200 of 200 ground
    truth estimated 300 documents to review (#1479).

    The sample is the first documents in listing order, not a random draw, so the
    fraction assumes ground truth is spread independently of key order. A set whose
    labelled files sort together is mis-sized in either direction; no set-wide
    ground-truth count is stored that could be read instead.

    Rounded up, so a sample holding any reviewable document never estimates zero.
    With nothing inspected there is no fraction to apply, and the whole set counts.
    """
    if inspected_docs <= 0:
        return max(0, set_size)
    reviewable_sampled = max(0, inspected_docs - ground_truth_docs)
    return max(0, -(-set_size * reviewable_sampled // inspected_docs))  # ceil


# Cap on how many documents the estimator reads confidences for. Every section on a
# page is read from S3, so a page costs in proportion to its sections rather than its
# documents: at 256 MB, 8-10s for 200 single-section documents and ~26s for 200
# four-section packets. 200 keeps the call inside one page and already pins the curve
# (10 reliability bins; document shape is measured from at most 20 sections). The
# cost is a wider docs-to-review range on very large sets, which sampledDocs and
# estimateConfidence report.
MAX_DOCS_FOR_ESTIMATE = 200

# Deadline on the reads behind any operation that samples the document list, so a
# slow set yields a narrower sample rather than a timeout. Shared by the estimator
# and the annotation queue's single-document lookup (objectKey); the queue itself
# reads summaries from DynamoDB and no labels. It is checked before every section
# read, not only between pages, because the cap above makes the sample a single page.
#
# It has to expire inside the dispatcher's 20s (_RESOLVER_READ_TIMEOUT_SECONDS in
# http_api_dispatcher): past that the caller already has a 504, however narrow the
# sample became. The rest of the 20s pays for a cold start (~1.7s measured), the
# reads before and after sampling, and the reads in flight when the deadline passes.
# For the annotation queue the deadline is set before its label-job harvest, which
# spends QUEUE_HARVEST_TIME_BUDGET_SECONDS of it.
#
# Not bounded by it: the listing of the set's whole baseline/ prefix that precedes
# each page's section reads. That time is spent from this budget, but the deadline
# is not checked inside it, and it grows with the size of the set rather than the
# page.
SAMPLING_TIME_BUDGET_SECONDS = 12

# Ceiling on baseline sections read to characterise document shape for the effort
# model. Each read is a separate S3 GET, and sets vary widely in sections per
# document, so the bound has to be on reads rather than on usable results.
MAX_SECTIONS_FOR_FIELD_SAMPLE = 40

# Shared by every labeling job a single request harvests. Copying results is
# several S3 calls per section, so a large set cannot finish in one pass; stopping
# short leaves the job RUNNING and the next poll continues.
#
# Like SAMPLING_TIME_BUDGET_SECONDS it has to expire inside the dispatcher's 20s
# (_RESOLVER_READ_TIMEOUT_SECONDS): the progress poll that spends it is reached
# through the dispatcher, and a harvest that used all of it answered 504 at the
# same moment it would have returned its progress. The deadline is checked
# between documents, so the rest pays for a cold start, the job and run reads
# before the harvest, the document whose copy is in flight when the deadline
# passes, and the progress write after it. A shorter pass costs nothing: the job
# stays RUNNING and the next poll resumes where this one stopped.
HARVEST_TIME_BUDGET_SECONDS = 12

# The annotation queue's harvest share of its own request. Kept well under
# SAMPLING_TIME_BUDGET_SECONDS, which the queue measures from before the harvest, so
# a harvest that uses all of its share still leaves a single-document lookup time to
# read the document's sections.
QUEUE_HARVEST_TIME_BUDGET_SECONDS = 4

# Document states the pipeline never leaves. A labeling job waiting on one of
# these would never complete, and every caller that shows a job re-harvests on a
# timer, so the wait is not free. Derived from the enum rather than spelled out, so
# a new terminal state cannot silently start hanging jobs.
TERMINAL_DOCUMENT_STATUSES = frozenset(
    s.value for s in (Status.FAILED, Status.ABORTED, Status.REDACTED_SUPERSEDED)
)

# How long a job waits for a document that has no tracking record at all before
# giving up on it. Absence cannot be distinguished from "not started yet", so this
# is deliberately far beyond any plausible processing time.
STALE_LABEL_JOB_HOURS = 6

# How many times a harvest may merge and re-attempt its progress write after
# another harvest of the same job wrote first.
#
# Small, because a rebuilt attempt here costs one GetItem and no S3 work at all:
# the conflict is resolved by taking the union of the two views, never by redoing
# the copying. Contention is bounded in practice by the number of open UI views of
# one job, and each loser's second attempt starts from the winner's state, so it
# collides only with a third writer. Exhausting the budget raises rather than
# writing unconditionally, because falling back to a blind write would be the
# defect this guard exists to prevent, and the next poll -- five seconds away -- is
# a harmless retry of the whole pass.
_MAX_HARVEST_WRITE_ATTEMPTS = 4


def _collect_doc_confidences(test_set_id):
    """Per-document minimum confidence, plus observed doc shape for the effort model.

    Reuses the same baseline read as the document list, so the estimator orders
    documents exactly as the reviewer will see them; an estimate over a different
    ordering would not describe the work the user is about to do.

    Returns ``(confidences, fields_per_doc, pages_per_doc, ground_truth_docs,
    alerts_per_doc, inspected_docs, whole_set_inspected)``. The
    two shape figures fall back to the module defaults when the baseline carries
    nothing to measure. ``ground_truth_docs`` counts inspected documents that already
    have ground truth and are therefore absent from ``confidences``.
    ``inspected_docs`` is how many documents the sample read, ground truth included:
    the denominator for scaling the sample's ground-truth fraction to the set.
    ``whole_set_inspected`` is True only when the listing ended inside the time
    budget. A page cut by the budget also ends with no token, so a listing that
    finished after the budget passed is reported as partial: the safe direction,
    since a partial sample is never called the whole set.
    """
    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    documents = []
    next_token = None
    deadline = time.monotonic() + SAMPLING_TIME_BUDGET_SECONDS

    while len(documents) < MAX_DOCS_FOR_ESTIMATE:
        page = get_test_set_documents(
            {
                "testSetId": test_set_id,
                "limit": min(200, MAX_DOCS_FOR_ESTIMATE - len(documents)),
                "nextToken": next_token,
            },
            deadline=deadline,
        )
        documents.extend(page.get("documents") or [])
        next_token = page.get("nextToken")
        if not next_token:
            break
        # A narrower sample still produces a usable estimate, and says so via
        # sampledDocs; a timeout produces nothing.
        if time.monotonic() > deadline:
            logger.warning(
                f"estimateReviewEffort({test_set_id}): stopped sampling at "
                f"{len(documents)} document(s) after "
                f"{SAMPLING_TIME_BUDGET_SECONDS}s; the estimate is based on that "
                "sample"
            )
            break

    whole_set_inspected = not next_token and time.monotonic() <= deadline

    confidences = []
    alert_counts = []
    ground_truth_docs = 0
    for doc in documents:
        if doc.get("minConfidence") is not None or doc.get("labelSource") in (
            None,
            LABEL_SOURCE_DRAFT,
        ):
            confidences.append(doc.get("minConfidence"))
            if doc.get("alertCount") is not None:
                alert_counts.append(int(doc["alertCount"]))
        else:
            ground_truth_docs += 1

    # Mean alerts per reviewable document — what the effort model charges for,
    # rather than every field in the document. None when no document carries
    # assessment data, so the model falls back to its assumed rate.
    alerts_per_doc = sum(alert_counts) / len(alert_counts) if alert_counts else None

    # Effort model input: the number of fields a reviewer has to check drives review
    # time far more than a global average does, so measure it where possible.
    # Bounded by sections READ, not by counts collected: a set whose baselines carry
    # no fields yet (an unlabeled set, or split-only ground truth with an empty
    # inference_result) yields no counts at all, so a success-based cap never trips
    # and this reads every section in the set one at a time.
    field_counts = []
    sections_read = 0

    def field_sample_done():
        return (
            sections_read >= MAX_SECTIONS_FOR_FIELD_SAMPLE
            or len(field_counts) >= 20
            or time.monotonic() > deadline
        )

    for doc in documents:
        if field_sample_done():
            break
        for section in doc.get("sections") or []:
            if field_sample_done():
                break
            key = section.get("baselineKey")
            if not key:
                continue
            sections_read += 1
            count = _count_baseline_fields(test_set_bucket, key)
            if count:
                field_counts.append(count)

    fields_per_doc = (
        sum(field_counts) / len(field_counts)
        if field_counts
        else DEFAULT_FIELDS_PER_DOC
    )
    # Sections stand in for pages: the baseline records sections, not page counts,
    # and a section is the unit a reviewer opens.
    section_counts = [len(doc.get("sections") or []) for doc in documents]
    pages_per_doc = (
        sum(section_counts) / len(section_counts)
        if section_counts
        else DEFAULT_PAGES_PER_DOC
    )
    return (
        confidences,
        fields_per_doc,
        max(1.0, pages_per_doc),
        ground_truth_docs,
        alerts_per_doc,
        len(documents),
        whole_set_inspected,
    )


def _count_baseline_fields(bucket, key):
    """Number of leaf fields in a baseline section result, or None if unreadable."""
    try:
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
        result = json.loads(body)
    except Exception as e:  # noqa: BLE001 — effort model input is best-effort
        logger.warning(f"Could not read baseline for field count {key}: {e}")
        return None

    def count(node):
        if isinstance(node, dict):
            return sum(count(v) for v in node.values()) or len(node)
        if isinstance(node, list):
            return sum(count(v) for v in node)
        return 1

    inference = result.get("inference_result")
    return count(inference) if inference else None


def _label_job_is_stale(job):
    """True when a job is old enough that a missing document will never arrive.

    A job whose ``createdAt`` is missing or unreadable counts as stale. Every job
    this resolver starts is stamped, so such a record is not a job it started: the
    shape arises when a harvest's final write lands after a label reset deleted the
    job, and recreates the item with only the fields it writes. Reading "cannot be
    aged" as "fresh" let that record (which names no documents, so covers the whole
    set) block re-grouping every document for good (#1746).
    """
    started = _parse_utc_timestamp(job.get("createdAt"))
    if started is None:
        return True
    age_hours = (datetime.now(timezone.utc) - started).total_seconds() / 3600.0
    return age_hours >= STALE_LABEL_JOB_HOURS


def _harvest_label_job(job, deadline=None):
    """Copy finished pipeline results into the test set's baseline as drafts.

    For each of the run's documents whose processing has completed, read the
    section extraction results the pipeline wrote and store them at
    ``{test_set_id}/baseline/<doc>/sections/<n>/result.json`` — the same layout
    the ground-truth editor and scoring already read — tagged
    ``labelSource=draft-machine`` with the per-field confidence preserved.

    Idempotent and non-destructive: a document already carrying a human-reviewed
    label is skipped, so re-harvesting (or re-running a job) never overwrites
    confirmed ground truth.

    Documents already copied are recorded on the job and not re-read. Without
    that, every poll re-did the whole set — several S3 reads and writes per
    section — so a large set grew slower to harvest the closer it got to done,
    and eventually could not finish inside the resolver timeout. ``deadline``
    (a :func:`time.monotonic` value) stops the pass early; the unfinished
    documents stay pending, so the job remains RUNNING and the next poll resumes
    where this one stopped.
    """
    test_set_id = job["testSetId"]
    job_id = job["jobId"]
    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])

    run = tracking_table.get_item(
        Key={"PK": f"testrun#{job_id}", "SK": "metadata"}
    ).get("Item")
    if not run:
        return _fail_label_job(job, f"Labeling run '{job_id}' not found")
    if run.get("Status") == "FAILED":
        return _fail_label_job(job, run.get("Error") or "Labeling run failed")

    wanted = set(job.get("objectKeys") or [])
    files = [f for f in (run.get("Files") or []) if not wanted or f in wanted]
    if not run.get("Files") and wanted:
        # The run records its file list only once the copier has listed the set,
        # moments after the job is created. A poll in that window saw no files,
        # nothing pending, and completed the job with nothing harvested, so a
        # re-extract reported success over unchanged fields. Until the list exists
        # the named documents are pending (each has no tracking record yet, which
        # the stale-job rule below bounds).
        files = sorted(wanted)

    done = set(job.get("harvestedFiles") or [])
    failed = list(job.get("failedFiles") or [])
    resolved = done | set(failed)
    # The documents this pass is waiting on, by name rather than as a count. The
    # names are what a merge after a lost write needs: another harvest of the same
    # job may have resolved one of them, and subtracting the set it wrote is exact,
    # where a count could only be guessed at. Recomputing the count from `files`
    # instead would be wrong in the other direction -- a document whose copy raised
    # below is deliberately in neither `done` nor `failed` and deliberately not
    # pending, so counting it would hold the job RUNNING forever.
    pending_files = set()
    out_of_time = False
    section_failure = None
    # Documents whose results this pass could not copy, with the reason. Neither
    # pending nor failed while anything else was labeled (they are retried while
    # the job is in flight), but they are why a job that labeled nothing failed.
    harvest_errors = {}
    for file_name in files:
        if file_name in resolved:
            continue
        if deadline is not None and time.monotonic() > deadline:
            # Remaining documents are pending, not lost: the job stays RUNNING and
            # the next poll picks them up.
            out_of_time = True
            pending_files.add(file_name)
            continue

        doc = tracking_table.get_item(
            Key={"PK": f"doc#{job_id}/{file_name}", "SK": "none"}
        ).get("Item")
        status = (doc or {}).get("ObjectStatus")
        if status != "COMPLETED":
            if doc is None and _label_job_is_stale(job):
                # No tracking item at all: either the copy never landed or the
                # document was removed. Indistinguishable from "not started yet" by
                # status, so it is only given up on once the job is far past any
                # plausible processing time.
                logger.warning(
                    f"Draft labeling job {job_id}: no tracking record for "
                    f"'{file_name}' after {STALE_LABEL_JOB_HOURS}h; recording it "
                    "as failed"
                )
                failed.append(file_name)
            elif status in TERMINAL_DOCUMENT_STATUSES:
                # Resolved with an error, not pending. Counting a document that has
                # already failed as pending left the job RUNNING forever — and every
                # caller that displays a job drives the harvest on a timer, so the
                # banner never cleared and each tick re-read the whole set.
                logger.warning(
                    f"Draft labeling job {job_id}: '{file_name}' ended {status}; "
                    "recording it as failed rather than waiting for it"
                )
                failed.append(file_name)
            else:
                pending_files.add(file_name)
            continue

        try:
            _write_draft_labels_for_doc(
                test_set_bucket,
                test_set_id,
                file_name,
                doc.get("Sections") or [],
                config_version=job.get("configVersion") or doc.get("ConfigVersion"),
                confidence_fingerprint=run.get("ConfidenceFingerprint") or None,
                only_section_id=job.get("sectionId") or None,
                only_section_expected=_section_expected(job),
                forced_class=job.get("forcedClass") or None,
                discard_drafts=bool(job.get("reextract")),
            )
            # Keep the queue's summary of this document current as its draft lands.
            _refresh_summary(test_set_id, file_name)
            # TestSetId on the pipeline document is how completeSectionReview knows
            # to write back to the baseline, tag the label reviewed-human and record
            # the curve observation; without it the save reports success and does
            # none of that.
            if not doc.get("TestSetId"):
                tracking_table.update_item(
                    Key={"PK": f"doc#{job_id}/{file_name}", "SK": "none"},
                    UpdateExpression="SET TestSetId = :tsid",
                    ExpressionAttributeValues={":tsid": test_set_id},
                )
            # Recorded only once both steps land, so a partial failure is retried.
            # Writing no sections still counts: that means every section was
            # already human-owned, which needs no draft.
            done.add(file_name)
        except _TargetSectionMissing as e:
            # A section-scoped run that did not produce its section will not
            # produce it on a later pass either; waiting would leave a job that
            # reports success with nothing written. The reason is the job's error,
            # because it is the one thing the reviewer can act on.
            logger.warning(f"Draft labeling job {job_id}: {e}; recording it as failed")
            failed.append(file_name)
            section_failure = str(e)
        except Exception as e:  # noqa: BLE001 — one bad doc must not fail the job
            # Deliberately not counted pending: a document that fails every time
            # would hold the job RUNNING forever. It is left out of the harvested
            # set, so it retries while the job is in flight and then stops.
            logger.error(
                f"Draft labeling: failed to harvest '{file_name}' for job {job_id}: {e}"
            )
            harvest_errors[file_name] = str(e)

    now = datetime.utcnow().isoformat() + "Z"
    job_key = {"PK": f"testset#{test_set_id}", "SK": _label_job_sk(job_id)}
    # What this pass read, and therefore what the write is allowed to assume is
    # still stored. Both are read-derived accumulating lists, so writing them back
    # blind discarded an overlapping harvest's progress: every caller that displays
    # a job drives this harvest on a five-second timer, and three separate UI
    # components do, so two passes over one job is the ordinary case rather than an
    # edge. What the loser dropped was not cosmetic -- a `failedFiles` entry lost
    # this way makes the next pass count an already-failed document as pending,
    # which is exactly the state that used to leave a job RUNNING forever.
    expected_done = sorted(job.get("harvestedFiles") or [])
    expected_failed = sorted(set(job.get("failedFiles") or []))
    for attempt in range(1, _MAX_HARVEST_WRITE_ATTEMPTS + 1):
        labeled = len(done)
        uncopied = sorted(set(harvest_errors) - done - set(failed))
        if pending_files:
            status = "RUNNING"
        elif (failed or uncopied) and not labeled:
            # Nothing to harvest and nothing left to wait for. A document whose
            # results could not be copied counts here: without it a one-document
            # job (every re-extract) whose copy raised ended COMPLETED with nothing
            # written, and the editor reported the re-extract as done (#1728).
            status = "FAILED"
        else:
            status = "COMPLETED"
        # A failed job is terminal, so a document it could not copy will not be
        # retried; it is recorded as failed so the count says why.
        failed_files = sorted(
            set(failed) | (set(uncopied) if status == "FAILED" else set())
        )
        update_expr = (
            "SET #st = :s, labeled = :n, harvestedFiles = :h, failedFiles = :f"
        )
        expr_values = {
            ":s": status,
            ":n": labeled,
            ":h": sorted(done),
            ":f": failed_files,
        }
        if status == "FAILED":
            update_expr += ", #er = :e"
            if section_failure:
                expr_values[":e"] = section_failure
            elif uncopied:
                name = uncopied[0]
                expr_values[":e"] = (
                    f"The results for '{name}' could not be copied into the test set "
                    f"({harvest_errors[name][:300]}), so nothing was written for it"
                    + (
                        f" or for {len(uncopied) - 1} other document(s)"
                        if len(uncopied) > 1
                        else ""
                    )
                    + ". Repeating it is safe."
                )
            else:
                expr_values[":e"] = (
                    f"All {len(set(failed))} document(s) failed processing; no "
                    "labels were produced"
                )
        if status in ("COMPLETED", "FAILED"):
            update_expr += ", completedAt = :c"
            expr_values[":c"] = now

        expr_names = {"#st": "status", "#h": "harvestedFiles", "#f": "failedFiles"}
        if status == "FAILED":
            expr_names["#er"] = "error"
        expr_values[":exp_h"] = expected_done
        expr_values[":exp_f"] = expected_failed
        # List equality in a condition is order-sensitive -- DynamoDB compares the
        # document, not the set -- so this holds only because every writer of these
        # two attributes stores them sorted, a few lines above (and `failedFiles`
        # deduplicated, which is why `expected_failed` applies `set` and
        # `expected_done` does not). Keep the `sorted(...)` when touching either.
        #
        # ⚠️ **A stored list this cannot reproduce is a silent permanent stall, not a
        # slow path, and the absorb in `get_draft_label_job` is half of why.** An
        # unsorted or duplicated stored list makes the condition false on every
        # attempt, the budget exhausts, this function raises -- and the poll then
        # absorbs that rejection and reports the stored row. Measured: the job stays
        # RUNNING across every poll with no error and no progress, indefinitely, where
        # the unguarded write normalised such a row on the first poll. The absorb is
        # still right (see the reasoning at it), because the rejection it is written
        # for does heal itself; the two comments have to be read together, because
        # neither is wrong on its own and the combination is what wedges. Reaching it
        # needs a writer outside this function -- a manual repair or a migration, since
        # every version of this code has stored both sorted.
        condition = (
            f"{_LABEL_JOB_EXISTS} "
            "AND (attribute_not_exists(#h) OR #h = :exp_h) "
            "AND (attribute_not_exists(#f) OR #f = :exp_f)"
        )
        try:
            db_client.update_item(
                key=job_key,
                update_expression=update_expr,
                expression_attribute_names=expr_names,
                expression_attribute_values=expr_values,
                condition_expression=condition,
            )
            break
        except DynamoDBError as e:
            if e.error_code != "ConditionalCheckFailedException":
                raise
            # Merge rather than redo. The expensive part of this pass -- reading
            # each document and writing its draft labels to S3 -- has already
            # happened and is idempotent, so a lost conflict must not discard it
            # and must not repeat it. Both attributes accumulate, so the union of
            # the two views is the correct settled state, and subtracting it from
            # the names still outstanding is what keeps the derived status honest
            # without recomputing it from the file list.
            fresh = db_client.get_item(job_key) or {}
            if not fresh:
                # The record was deleted, not raced: a label reset removed it. The
                # set's status is left as the reset wrote it too.
                logger.info(
                    f"Draft labeling job {job_id}: the job was deleted while it "
                    "was being harvested; not recording this pass"
                )
                raise _LabelJobGone(job_id)
            if attempt == _MAX_HARVEST_WRITE_ATTEMPTS:
                raise
            expected_done = sorted(fresh.get("harvestedFiles") or [])
            expected_failed = sorted(set(fresh.get("failedFiles") or []))
            done |= set(expected_done)
            failed = sorted(set(failed) | set(expected_failed))
            pending_files -= done | set(failed)
            # The pass that wrote first may have recorded why a section-scoped
            # re-extract failed; this pass did not see that, and must not replace
            # the reason with the generic one.
            if not section_failure and fresh.get("sectionId") and fresh.get("error"):
                section_failure = fresh["error"]
            logger.info(
                f"Draft labeling job {job_id}: another harvest wrote first; "
                f"merging and retrying (attempt {attempt} of "
                f"{_MAX_HARVEST_WRITE_ATTEMPTS})"
            )

    meta_expr = "SET labelJobStatus = :s"
    meta_values = {":s": status}
    if status == "COMPLETED":
        # The set now carries machine labels; publishing freezes them as unreviewed.
        meta_expr += ", labelState = :ls"
        meta_values[":ls"] = "draft"
    db_client.update_item(
        key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
        update_expression=meta_expr,
        expression_attribute_values=meta_values,
    )

    logger.info(
        f"Draft labeling job {job_id}: labeled={labeled} pending={len(pending_files)} "
        f"failed={len(set(failed))} status={status}"
        + (
            f" (stopped after {HARVEST_TIME_BUDGET_SECONDS}s; resuming on the "
            "next poll)"
            if out_of_time
            else ""
        )
    )
    updated = dict(job)
    updated.update(
        {
            "status": status,
            "labeled": labeled,
            "harvestedFiles": sorted(done),
            "failedFiles": failed_files,
        }
    )
    if status == "FAILED":
        updated["error"] = expr_values[":e"]
    if status in ("COMPLETED", "FAILED"):
        updated["completedAt"] = now
    return updated


class _TargetSectionMissing(Exception):
    """A section-scoped run did not produce the targeted section as it was asked to."""


class _LabelJobGone(ResourceNotFound):
    """The labeling job's record was deleted after it was read (#1757).

    A label reset deletes every job record of the set. A harvest that read the job
    before the reset and wrote after it used to recreate the record, with no
    ``createdAt`` and no document list, and put the set's label state back; the job
    writes are conditional on the record existing, and this is raised instead.
    """

    def __init__(self, job_id):
        super().__init__(f"Labeling job '{job_id}' not found")


# Every write to an existing job record carries this, so a reset that deleted the
# record between the writer's read and its write wins (#1757).
_LABEL_JOB_EXISTS = "attribute_exists(PK)"


def _read_json_or_none(bucket, key):
    """A JSON object from S3, or None when it is absent or unreadable."""
    try:
        return json.loads(s3_client.get_object(Bucket=bucket, Key=key)["Body"].read())
    except Exception:  # noqa: BLE001 — absent and unreadable both mean "not that section"
        return None


def _section_expected(job):
    """``(class, page indices)`` a section-scoped job's section must come back with.

    ``None`` for a job that recorded neither (any other job).
    """
    cls = job.get("sectionClass")
    pages = job.get("sectionPages")
    if not cls and not pages:
        return None
    return cls, [int(i) for i in pages or []]


def _write_draft_labels_for_doc(
    test_set_bucket,
    test_set_id,
    file_name,
    sections,
    config_version=None,
    confidence_fingerprint=None,
    only_section_id=None,
    only_section_expected=None,
    forced_class=None,
    discard_drafts=False,
):
    """Write one document's sections into the test-set baseline as draft labels.

    Returns True if anything was written. Sections already reviewed by a human
    are left untouched.

    Sections a previous run wrote that this one no longer produces are pruned —
    see :func:`_prune_superseded_draft_sections`.

    ``only_section_id`` is set for a section-scoped re-extract: that one section is
    written and nothing else is read, written or pruned, because the run
    re-extracted the other sections only to keep its copy of the document whole.
    Raises :class:`_TargetSectionMissing` when the run produced no such section, or
    produced it with a class or pages other than ``only_section_expected``. That is
    what a run that never applied the forced grouping looks like — Bedrock Data
    Automation mode, for one, does not run the classification step that applies it
    — and writing its section would put another span's fields into this label.

    ``forced_class`` is set for a whole-document re-extract under a corrected class.
    Every section that would be written must come back as that class, checked
    before anything is written, or :class:`_TargetSectionMissing` is raised: a run
    that did not apply the class (Bedrock Data Automation mode, again) would
    otherwise replace the class the reviewer just corrected with the one they
    corrected it from.

    ``discard_drafts`` is set for a re-extract: each section written back loses its
    draft, whose edits were made over the fields just replaced. Otherwise (a Generate
    draft labels run) the draft is kept and only loses its EXTRACTED_AS_CLASS_KEY.
    """
    if only_section_id is not None:
        sections = [
            section
            for section in sections
            if str(section.get("Id") or section.get("SectionId") or "")
            == str(only_section_id)
            and (section.get("OutputJSONUri") or "").startswith("s3://")
        ]
        if not sections:
            raise _TargetSectionMissing(
                f"the run produced no section '{only_section_id}' for '{file_name}'"
            )
    if forced_class is not None:
        _check_forced_class_applied(
            test_set_bucket, test_set_id, file_name, sections, forced_class
        )
    wrote = False
    written_section_ids = set()
    for section in sections:
        section_id = str(section.get("Id") or section.get("SectionId") or "")
        output_uri = section.get("OutputJSONUri") or ""
        if not section_id or not output_uri.startswith("s3://"):
            continue

        baseline_key = (
            f"{test_set_id}/baseline/{file_name}/sections/{section_id}/result.json"
        )
        protected, existing_label = _read_existing_label(test_set_bucket, baseline_key)
        if protected:
            logger.info(f"Draft labeling: keeping reviewed label at {baseline_key}")
            continue

        src_bucket, src_key = output_uri[len("s3://") :].split("/", 1)
        body = s3_client.get_object(Bucket=src_bucket, Key=src_key)["Body"].read()
        result = json.loads(body)
        if only_section_expected is not None:
            want_class, want_pages = only_section_expected
            got_class = (result.get("document_class") or {}).get("type")
            got_pages = [
                int(i)
                for i in (result.get("split_document") or {}).get("page_indices") or []
            ]
            if got_class != want_class or got_pages != want_pages:
                raise _TargetSectionMissing(
                    f"The run did not keep section {section_id} as asked: it came back "
                    f"as {got_class!r} on page indices {got_pages}, not {want_class!r} "
                    f"on {want_pages}. Nothing was written. A configuration that uses "
                    "Bedrock Data Automation does not apply a forced grouping."
                )
            # Read again now, not when the run started: the document can be
            # re-grouped while the run is in flight, and a re-group renumbers
            # sections, so this id may now name other pages — or keep its pages
            # under a class the reviewer chose after this run started.
            current = _read_json_or_none(test_set_bucket, baseline_key)
            current_pages = [
                int(i)
                for i in ((current or {}).get("split_document") or {}).get(
                    "page_indices"
                )
                or []
            ]
            current_class = ((current or {}).get("document_class") or {}).get("type")
            if current is None:
                raise _TargetSectionMissing(
                    f"Section {section_id} was removed while it was being "
                    "re-extracted. Nothing was written."
                )
            if current_pages != want_pages or current_class != want_class:
                raise _TargetSectionMissing(
                    f"Section {section_id} was changed while it was being "
                    f"re-extracted (it is now {current_class!r} on page indices "
                    f"{current_pages}, was {want_class!r} on {want_pages}). Nothing "
                    "was written; re-extract it again."
                )

        explainability = result.get("explainability_info")
        inference = result.get("inference_result")
        min_conf = _min_confidence(explainability, inference)
        result["labelSource"] = LABEL_SOURCE_DRAFT
        # completeSectionReview keys the confidence curve on
        # metadata.config_version, so without it review observations land in the
        # version-agnostic curve while scoring observations go to the per-version
        # one, and the two halves of the calibration signal never combine.
        if config_version or confidence_fingerprint:
            metadata = result.get("metadata")
            if not isinstance(metadata, dict):
                metadata = {}
            if config_version:
                metadata.setdefault("config_version", config_version)
            # The revision family that drafted these labels, from the run item
            # (#698): completeSectionReview keys the curve on it beside the
            # config version, so a later model swap starts a new curve.
            if confidence_fingerprint:
                metadata.setdefault("confidence_fingerprint", confidence_fingerprint)
            result["metadata"] = metadata
        if min_conf is not None:
            result["minConfidence"] = min_conf
            threshold = _confidence_threshold(explainability, inference)
            if threshold is not None:
                result["confidenceThreshold"] = threshold
        # The trail belongs to the label, not to one revision of its values: a
        # re-extract replacing a reviewed label records who asked for it there, and
        # that entry, with every earlier one, must outlive the write-back.
        history = (existing_label or {}).get("_editHistory")
        if isinstance(history, list) and history:
            result["_editHistory"] = history

        s3_client.put_object(
            Bucket=test_set_bucket,
            Key=baseline_key,
            Body=json.dumps(result, indent=2).encode("utf-8"),
            ContentType="application/json",
        )
        written_section_ids.add(section_id)
        wrote = True
        if discard_drafts:
            # Not best-effort: a draft left in place is what the editor opens and
            # what Process Changes applies, so a failure here fails the document.
            _labels().delete_draft(test_set_id, file_name, section_id)
        else:
            # The run's output carries no EXTRACTED_AS_CLASS_KEY, so the label above
            # has none; the section's draft, which the editor opens instead, must not
            # keep one.
            _clear_draft_extracted_as(test_set_id, file_name, section_id)

    if wrote and only_section_id is None:
        _prune_superseded_draft_sections(
            test_set_bucket, test_set_id, file_name, written_section_ids
        )

    return wrote


def _check_forced_class_applied(
    test_set_bucket, test_set_id, file_name, sections, forced_class
):
    """Raise :class:`_TargetSectionMissing` unless every section the harvest would
    write came back as ``forced_class``. Sections it keeps are not checked."""
    for section in sections:
        section_id = str(section.get("Id") or section.get("SectionId") or "")
        output_uri = section.get("OutputJSONUri") or ""
        if not section_id or not output_uri.startswith("s3://"):
            continue
        baseline_key = (
            f"{test_set_id}/baseline/{file_name}/sections/{section_id}/result.json"
        )
        if _existing_label_is_human(test_set_bucket, baseline_key):
            continue
        src_bucket, src_key = output_uri[len("s3://") :].split("/", 1)
        result = _read_json_or_none(src_bucket, src_key)
        if result is None:
            # Missing or unreadable, which is not the run ignoring the class: the
            # writer's own read then fails and reports it as a copy failure.
            continue
        got_class = (result.get("document_class") or {}).get("type")
        if got_class != forced_class:
            raise _TargetSectionMissing(
                f"The run did not apply the corrected class: '{file_name}' came back "
                f"as {got_class!r}, not {forced_class!r}, so nothing was written. A "
                "configuration that uses Bedrock Data Automation classifies the "
                "document itself and does not apply a corrected class. The class "
                "is still corrected on this document; correct its fields by hand, "
                "or re-extract under a configuration that does not use Bedrock Data "
                "Automation."
            )


def _prune_superseded_draft_sections(
    test_set_bucket, test_set_id, file_name, written_section_ids
):
    """Delete draft sections a previous run wrote that this one did not produce.

    Draft labeling writes one object per section, so a re-run producing fewer
    sections leaves orphans behind. They are not inert: a document's confidence is
    the minimum across its sections, so a stale low-confidence orphan holds the
    document's score down after a corrected run, and it still appears in the
    annotation queue and in scoring.

    Only the document's own ``draft-machine`` sections are eligible; ground truth is
    never touched. Runs only when this run wrote at least one section, so a partial
    failure cannot empty an existing baseline.
    """
    prefix = f"{test_set_id}/baseline/{file_name}/sections/"
    try:
        paginator = s3_client.get_paginator("list_objects_v2")
        existing = []
        for page in paginator.paginate(Bucket=test_set_bucket, Prefix=prefix):
            existing.extend(obj["Key"] for obj in page.get("Contents", []))
    except Exception as e:  # noqa: BLE001 — pruning must not fail the harvest
        logger.warning(f"Could not list baseline sections under {prefix}: {e}")
        return

    removed = 0
    for key in existing:
        if not key.endswith("/result.json"):
            continue
        section_id = key[len(prefix) :].split("/")[0]
        if section_id in written_section_ids:
            continue
        # Only a prior machine draft is disposable.
        if _existing_label_is_human(test_set_bucket, key):
            continue
        try:
            s3_client.delete_object(Bucket=test_set_bucket, Key=key)
            removed += 1
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not prune superseded draft section {key}: {e}")

    if removed:
        logger.info(
            f"Pruned {removed} superseded draft section(s) for {file_name}: this "
            f"run produced sections {sorted(written_section_ids)}"
        )


def _existing_label_is_human(bucket, key):
    """True if an existing baseline label must not be overwritten by a draft.

    Anything present counts as human-owned unless explicitly tagged a machine draft.
    An uploaded baseline carries no labelSource at all, so absence of the tag is
    protective, not permissive: only a prior draft-machine label is replaceable.
    """
    return _read_existing_label(bucket, key)[0]


def _read_existing_label(bucket, key):
    """``(protected, label)`` for an existing baseline label, read once.

    ``protected`` is :func:`_existing_label_is_human`'s answer; ``label`` is the
    parsed label when it is a JSON object, else None.
    """
    try:
        body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception:
        return False, None  # No existing label (or unreadable) — safe to write.
    try:
        label = json.loads(body)
    except Exception:
        # Present but unparseable: not safe to clobber.
        return True, None
    if not isinstance(label, dict):
        return True, None
    return label.get("labelSource") != LABEL_SOURCE_DRAFT, label


def _fail_label_job(job, message):
    """Record the job FAILED, and the set's job status with it.

    Raises :class:`_LabelJobGone`, writing nothing, when the job's record no longer
    exists: a label reset deleted it, and failing it would recreate it.
    """
    try:
        db_client.update_item(
            key={
                "PK": f"testset#{job['testSetId']}",
                "SK": _label_job_sk(job["jobId"]),
            },
            update_expression="SET #st = :s, #er = :e",
            expression_attribute_names={"#st": "status", "#er": "error"},
            expression_attribute_values={":s": "FAILED", ":e": message},
            condition_expression=_LABEL_JOB_EXISTS,
        )
    except DynamoDBError as e:
        if e.error_code != "ConditionalCheckFailedException":
            raise
        logger.info(
            f"Draft labeling job {job['jobId']} was deleted before it could be "
            f"recorded as failed ({message}); leaving it deleted"
        )
        raise _LabelJobGone(job["jobId"]) from e
    db_client.update_item(
        key={"PK": f"testset#{job['testSetId']}", "SK": "metadata"},
        update_expression="SET labelJobStatus = :s",
        expression_attribute_values={":s": "FAILED"},
    )
    logger.error(f"Draft labeling job {job['jobId']} failed: {message}")
    updated = dict(job)
    updated.update({"status": "FAILED", "error": message})
    return updated


def remove_documents_from_test_set(args):
    """Remove named documents from a test set (delete input + baseline objects).

    Deletes, for each requested file name, the ``{id}/input/<file>`` object and the
    whole ``{id}/baseline/<file>/`` folder, then recounts fileCount. Membership edits
    target the mutable working draft; a later publish cuts the next version.
    """
    test_set_id = args["testSetId"]
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    file_names = args["fileNames"]
    logger.info(f"Removing {len(file_names)} document(s) from test set {test_set_id}")

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")
    # A harvest in progress writes a baseline for each document as its run
    # finishes; deleting a document under it leaves that baseline orphaned as
    # "Extra baseline files". A copier or extractor in flight recounts on
    # completion and would overwrite the count computed here.
    if meta.get("labelJobStatus") == "RUNNING":
        raise ValueError(
            f"Test set '{test_set_id}' is being draft-labeled; wait for the job "
            "to finish before removing documents"
        )
    if meta.get("status") in IN_FLUX_TEST_SET_STATUSES:
        raise ValueError(
            f"Test set '{test_set_id}' is busy ({meta.get('status')}); try again "
            "when it is COMPLETED"
        )
    for file_name in file_names:
        if not file_name or file_name.startswith("/") or "//" in file_name:
            raise ValueError(f"Invalid document name: {file_name!r}")

    test_set_bucket = os.environ["TEST_SET_BUCKET"]

    removed = 0
    not_found = []
    for file_name in file_names:
        input_key = f"{test_set_id}/input/{file_name}"
        # Only a current member is removed. The baseline folder is purged by
        # prefix, so a name that is not a document (a directory segment such as
        # ``folder`` for ``folder/a.pdf``) would otherwise remove the labels of
        # every document beneath it.
        if not _object_exists(test_set_bucket, input_key):
            logger.warning(
                "Not removing %r from test set %s: it is not a document in the set",
                file_name,
                test_set_id,
            )
            not_found.append(file_name)
            continue
        # Members stored beneath this one keep their baselines under its baseline
        # folder too; those are not this document's to delete.
        nested = {
            key[len(f"{test_set_id}/input/") :]
            for key in nested_document_keys(s3_client, test_set_bucket, input_key)
        }
        baseline_root = f"{test_set_id}/baseline/{file_name}"
        nested_baselines = {f"{test_set_id}/baseline/{name}" for name in nested}
        keys_to_delete = [input_key]
        # The baseline folder may contain nested section results.
        paginator = s3_client.get_paginator("list_objects_v2")
        for page in paginator.paginate(
            Bucket=test_set_bucket, Prefix=f"{baseline_root}/"
        ):
            for obj in page.get("Contents", []):
                if is_own_output(obj["Key"], baseline_root, nested_baselines):
                    keys_to_delete.append(obj["Key"])

        if keys_to_delete:
            # delete_objects caps at 1000 keys per request.
            for i in range(0, len(keys_to_delete), 1000):
                s3_client.delete_objects(
                    Bucket=test_set_bucket,
                    Delete={
                        "Objects": [{"Key": k} for k in keys_to_delete[i : i + 1000]]
                    },
                )
            removed += 1
        # Its drafts too, while the item that indexes them still exists: once the
        # document is forgotten nothing would reach them. Best-effort.
        try:
            _labels().delete_document_drafts(test_set_id, file_name)
        except Exception as e:  # noqa: BLE001 — the document itself is gone
            logger.warning(
                f"Could not delete the drafts of {test_set_id}/{file_name}: {e}"
            )

    if not_found and not removed:
        raise ResourceNotFound(
            f"Not a document in test set '{test_set_id}': {', '.join(not_found)}"
        )

    # Only the count is used, so an unlabeled set must still recount.
    validation = _validate_test_set_files(
        s3_client, test_set_bucket, test_set_id, allow_unlabeled=True
    )
    if validation.get("validation_failed"):
        # Transient S3 error inside the validator — its `input_count=0`
        # placeholder is NOT a real observation. Writing it to fileCount
        # would overwrite the correct count with 0. Bail on the counter
        # update and let the reconcile fix the row on the next
        # getTestSets when S3 recovers. fileCount stays at
        # (pre-delete-count - len(deletions)) via S3 side effect on the
        # next successful validation.
        logger.warning(
            f"Skipping fileCount update for {test_set_id}: validator failed "
            f"transiently ({validation.get('error')}). Reconcile will pick "
            "up the correct count on the next getTestSets."
        )
        # The count is unknown here, so the marker is written regardless: it is
        # harmless on a set that still has documents and vital on one that does not.
        _write_keep_marker(test_set_id)
        return {
            "id": test_set_id,
            "name": meta.get("name"),
            "fileCount": _as_int(meta.get("fileCount")) or 0,
            "status": meta.get("status"),
            "createdAt": meta.get("createdAt"),
            "lastAddResult": _removal_summary(removed, not_found),
        }
    new_count = validation.get("input_count", 0)
    if new_count == 0:
        _write_keep_marker(test_set_id)
    # Two REMOVEs in one UpdateItem:
    #  - lastAddResult is the ASYNCHRONOUS add flow's completion notice; this
    #    mutation is synchronous, so the caller sees the count in the response
    #    and persisting a second copy on the record produced an immortal alert
    #    that client-side dismissal could not remove.
    #  - contentSignature is dropped so the next getTestSets reconcile takes
    #    the full path once and rebuilds it — the file listing we just did
    #    doesn't include the '.source' bit the reconcile's signature also folds
    #    in, so we can't cheaply build a correct new signature here. Otherwise
    #    every remove would leave a stale signature that burns a wasted full
    #    validate + DDB write on the next poll.
    _get_tracking_table().update_item(
        Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
        UpdateExpression="SET fileCount = :c REMOVE lastAddResult, contentSignature",
        ExpressionAttributeValues={":c": new_count},
    )
    # Drop the warm-container memo so this container's next getTestSets
    # doesn't short-circuit on the pre-remove signature. The signature-
    # divergence check in _within_reconcile_ttl would catch this anyway
    # (DDB row's contentSignature was just REMOVEd), but popping is cheap
    # and explicit.
    _RECONCILE_MEMO.pop(test_set_id, None)

    logger.info(
        f"Removed {removed} document(s) from test set {test_set_id}; "
        f"{new_count} remaining"
    )
    return {
        "id": test_set_id,
        "name": meta.get("name"),
        "fileCount": new_count,
        "status": meta.get("status"),
        "createdAt": meta.get("createdAt"),
        "lastAddResult": _removal_summary(removed, not_found),
    }


def _removal_summary(removed, not_found):
    summary = f"Removed {removed} document(s)"
    if not_found:
        summary += f"; not in the set: {', '.join(not_found)}"
    return summary


def clear_draft_labels(args):
    """Delete a test set's machine draft labels, keeping its documents.

    The harvest replaces a draft only when the new run produces a section for it, so
    a run that splits a document differently leaves orphans that drag the document's
    confidence down; this returns the set to a clean unlabeled state.

    Only ``draft-machine`` labels are removed. Reviewed, uploaded and generated
    ground truth survives, so a config retry cannot discard human work.

    Also resets the set's ``labelState`` — see the comment at the update below for
    why the reconciler cannot be left to do it.
    """
    test_set_id = args["testSetId"]
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    paginator = s3_client.get_paginator("list_objects_v2")
    candidates = []
    for page in paginator.paginate(
        Bucket=test_set_bucket, Prefix=f"{test_set_id}/baseline/"
    ):
        candidates.extend(
            obj["Key"]
            for obj in page.get("Contents", [])
            if obj["Key"].endswith("/result.json")
        )

    to_delete = [
        key
        for key in candidates
        # is_draft already implies not-human (it requires an explicit
        # draft-machine tag), so checking both doubled the S3 GETs per section
        # for no added safety.
        if _existing_label_is_draft(test_set_bucket, key)
    ]

    for i in range(0, len(to_delete), 1000):
        s3_client.delete_objects(
            Bucket=test_set_bucket,
            Delete={"Objects": [{"Key": k} for k in to_delete[i : i + 1000]]},
        )

    kept = len(candidates) - len(to_delete)
    # Without dropping the label-job pointer the set keeps reporting a job whose
    # output no longer exists.
    # Cleared, never written: a synchronous operation returns its count in the
    # response, so persisting a second copy only created an alert nothing could
    # retract. See clear_draft_labels for the full reasoning.
    #
    # Two independent skip-markers have to be invalidated here, because two different
    # reconcilers memoize against this row:
    #
    #  - labelProbedFileCount guards _reconcile_label_state, which is keyed on
    #    fileCount. Clearing drafts deletes baseline objects without changing
    #    membership, so the marker still matches and the set is skipped on every
    #    subsequent list. Observed on a dev stack: a set cleared for a retest kept
    #    reporting "Draft (machine)" and a 97.6% estimated accuracy while every one of
    #    its 100 documents read "Unlabeled", permanently.
    #  - contentSignature (plus the in-process memo) guards the file-listing
    #    reconcile. We just deleted baselines from S3, so the memoized signature no
    #    longer describes the bucket.
    #
    # Dropping the label probe marker is also what makes the ambiguous case correct.
    # With no drafts left the state is knowably "unlabeled"; with some non-draft labels
    # surviving it depends on whether coverage is still complete across documents,
    # which `kept` (a count of label objects) cannot answer. So invalidate the marker
    # and let the reconciler re-derive it through _validate_test_set_files — the same
    # helper registration uses, so the two cannot disagree about what "labeled" means.
    if kept == 0:
        db_client.update_item(
            key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            update_expression=(
                "SET labelState = :u "
                "REMOVE lastAddResult, labelJobId, labelJobStatus, "
                "labelProbedFileCount, contentSignature"
            ),
            expression_attribute_values={":u": "unlabeled"},
        )
    else:
        db_client.update_item(
            key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            update_expression=(
                "REMOVE lastAddResult, labelJobId, labelJobStatus, "
                "labelProbedFileCount, contentSignature"
            ),
        )
    _RECONCILE_MEMO.pop(test_set_id, None)

    logger.info(
        f"Cleared {len(to_delete)} draft label section(s) from {test_set_id}; "
        f"kept {kept} non-draft label(s)"
    )
    return {
        "id": test_set_id,
        "name": meta.get("name"),
        "fileCount": _as_int(meta.get("fileCount")) or 0,
        "status": meta.get("status"),
        "createdAt": meta.get("createdAt"),
        "lastAddResult": f"Cleared {len(to_delete)} draft label section(s)",
    }


def reset_test_set_labels(args):
    """Return a test set to unlabeled, discarding every label including reviewed ones.

    The destructive counterpart to :func:`clear_draft_labels`, which spares human
    work by design and therefore cannot return an annotated set to a clean state.
    Admin-only, and the UI requires the set id to be typed to confirm.

    Five kinds of state have to go together, or the set is left inconsistent:

    * every baseline section, including ``reviewed-human`` and uploaded ground truth
    * HITL attributes on the pipeline documents of the set's labeling runs —
      otherwise the queue still reports the set fully reviewed with no labels present
    * the labeling-job records
    * the confidence-curve observations, which would otherwise let the next run's
      estimate claim evidence from labels that no longer exist
    * ``labelState`` and the label-job pointers on the set's metadata

    Documents under ``{id}/input/`` are never touched: this resets labels, not
    membership.
    """
    test_set_id = args["testSetId"]
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")

    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    paginator = s3_client.get_paginator("list_objects_v2")
    keys = []
    for page in paginator.paginate(
        Bucket=test_set_bucket, Prefix=f"{test_set_id}/baseline/"
    ):
        keys.extend(obj["Key"] for obj in page.get("Contents", []))

    for i in range(0, len(keys), 1000):
        s3_client.delete_objects(
            Bucket=test_set_bucket,
            Delete={"Objects": [{"Key": k} for k in keys[i : i + 1000]]},
        )

    _clear_review_state_for_label_jobs(test_set_id)

    now = f"Reset {len(keys)} label object(s)"
    # Cleared, never written: a synchronous operation returns its count in the
    # response, so persisting a second copy only created an alert nothing could
    # retract. See clear_draft_labels for the full reasoning.
    # contentSignature is dropped so the next warm-container reconcile within
    # the TTL window doesn't skip on a stale signature — every baseline just
    # went away, so the memoized signature no longer describes S3.
    db_client.update_item(
        key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
        update_expression=(
            "SET labelState = :u "
            "REMOVE lastAddResult, labelJobId, labelJobStatus, contentSignature"
        ),
        expression_attribute_values={":u": "unlabeled"},
    )
    _RECONCILE_MEMO.pop(test_set_id, None)

    logger.info(f"Reset {test_set_id}: deleted {len(keys)} baseline object(s)")
    return {
        "id": test_set_id,
        "name": meta.get("name"),
        "fileCount": _as_int(meta.get("fileCount")) or 0,
        "status": meta.get("status"),
        "createdAt": meta.get("createdAt"),
        "lastAddResult": now,
    }


# HITL attributes written by the review API. Cleared wholesale on reset, since a
# document whose labels are gone must not still read as reviewed.
_HITL_ATTRS = (
    "HITLStatus",
    "HITLCompleted",
    "HITLReviewHistory",
    # A long review history is folded here (idp_common.stored_pages).
    "HITLReviewHistoryCompressed",
    "HITLSectionsCompleted",
    "HITLSectionsPending",
    "HITLSectionsSkipped",
    "HITLReviewOwner",
    "HITLReviewOwnerEmail",
    "HITLReviewedBy",
    "HITLReviewedByEmail",
    "HITLPendingReview",
)


def _clear_review_state_for_label_jobs(test_set_id):
    """Drop review state, labeling jobs and curve observations for a test set.

    Best-effort per item: a document that cannot be updated must not abort the
    reset and leave the set half-cleared.
    """
    tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
    items = []
    start_key = None
    # Bounded rather than `while True`: a query that keeps returning the same
    # continuation token would otherwise spin until the Lambda timeout. A test set
    # carries one metadata item plus a handful of job and curve records, so this
    # ceiling is far above any real set.
    for _ in range(100):
        page = db_client.query(
            key_condition_expression="PK = :pk",
            expression_attribute_values={":pk": f"testset#{test_set_id}"},
            exclusive_start_key=start_key,
        )
        items.extend(page.get("Items") or [])
        next_key = page.get("LastEvaluatedKey")
        if not next_key or next_key == start_key:
            break
        start_key = next_key

    remove_expr = "REMOVE " + ", ".join(_HITL_ATTRS)
    for item in items:
        sk = item.get("SK", "")
        if sk.startswith("labeljob#"):
            job_id = item.get("jobId")
            for file_name in item.get("objectKeys") or []:
                try:
                    tracking_table.update_item(
                        Key={"PK": f"doc#{job_id}/{file_name}", "SK": "none"},
                        UpdateExpression=remove_expr,
                    )
                except Exception as e:  # noqa: BLE001 — one doc must not stop the reset
                    logger.warning(f"Could not clear review state for {file_name}: {e}")
            db_client.delete_item({"PK": f"testset#{test_set_id}", "SK": sk})
        elif sk.startswith("curve#"):
            db_client.delete_item({"PK": f"testset#{test_set_id}", "SK": sk})


def _existing_label_is_draft(test_set_bucket, key):
    """True when this label is explicitly a machine draft.

    Not the inverse of "human": a baseline with no labelSource is ground truth
    supplied when the set was created, and deleting it would destroy user data.
    """
    try:
        body = s3_client.get_object(Bucket=test_set_bucket, Key=key)["Body"].read()
        return json.loads(body).get("labelSource") == LABEL_SOURCE_DRAFT
    except Exception as e:  # noqa: BLE001 — an unreadable label is not deletable
        logger.warning(f"Could not read {key} to check label source: {e}")
        return False


def update_test_set(args):
    logger.info(f"Updating test set: {args}")

    input_data = args["input"]
    test_set_id = input_data["id"]
    description = input_data.get("description")
    document_class_type = input_data.get("documentClassType")

    # Validate description if provided
    if description is not None and not validate_description(description):
        raise ValueError("Description cannot exceed 500 characters")

    # Look up existing test set
    item = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})

    if not item:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    # Build update expression dynamically
    update_parts = []
    expression_values = {}
    expression_names = {}

    if description is not None:
        update_parts.append("#desc = :desc")
        expression_values[":desc"] = description
        expression_names["#desc"] = "description"

    if input_data.get("claimLeaseMinutes") is not None:
        # The reminder time limit for assigned documents (the field keeps its name).
        update_parts.append("TimeLimitMinutes = :lease")
        expression_values[":lease"] = validate_time_limit(
            input_data["claimLeaseMinutes"]
        )

    # Check if we need to remove documentClassType
    remove_expression = False
    if "documentClassType" in input_data and document_class_type is None:
        # Explicitly remove documentClassType if set to None
        remove_expression = True
    elif document_class_type is not None:
        # Set documentClassType to the new value
        update_parts.append("documentClassType = :docType")
        expression_values[":docType"] = document_class_type

    if not update_parts and not remove_expression:
        # No updates requested, just return current item
        return {
            "id": item["id"],
            "name": item["name"],
            "description": item.get("description", ""),
            "filePattern": item.get("filePattern", ""),
            "fileCount": item.get("fileCount"),
            "status": item.get("status"),
            "createdAt": item["createdAt"],
            "documentClassType": item.get("documentClassType"),
        }

    # Perform the update
    tracking_table = os.environ["TRACKING_TABLE"]
    table = boto3.resource("dynamodb").Table(tracking_table)

    # Build update expression
    update_expression = ""
    if update_parts:
        update_expression = f"SET {', '.join(update_parts)}"
    if remove_expression:
        if update_expression:
            update_expression += " REMOVE documentClassType"
        else:
            update_expression = "REMOVE documentClassType"

    update_kwargs = {
        "Key": {"PK": f"testset#{test_set_id}", "SK": "metadata"},
        "UpdateExpression": update_expression,
        "ReturnValues": "ALL_NEW",
    }

    if expression_names:
        update_kwargs["ExpressionAttributeNames"] = expression_names
    if expression_values:
        update_kwargs["ExpressionAttributeValues"] = expression_values

    response = table.update_item(**update_kwargs)
    updated_item = response["Attributes"]

    logger.info(f"Updated test set {test_set_id}")

    return {
        "id": updated_item["id"],
        "name": updated_item["name"],
        "description": updated_item.get("description", ""),
        "filePattern": updated_item.get("filePattern", ""),
        "fileCount": updated_item.get("fileCount"),
        "status": updated_item.get("status"),
        "createdAt": updated_item["createdAt"],
        "documentClassType": updated_item.get("documentClassType"),
        "claimLeaseMinutes": time_limit_minutes(updated_item),
    }


#: Written by ``deleteTestSets`` while it removes a set's files. Deliberately not an
#: in-progress status: a delete that stopped partway leaves the row here, and deleting
#: the set again must be allowed.
DELETING_TEST_SET_STATUS = "DELETING"


def _claim_test_set_for_deletion(test_set_id):
    """Mark a set DELETING, refusing one whose contents a job is still writing.

    One conditional write, so the check and the claim cannot be separated: a
    copier, generator or dataset deployer that holds the row in an in-progress
    status keeps it, and the delete is refused rather than run underneath it.
    Holding the row while the files go is also what stops ``getTestSets`` from
    registering the half-deleted folder as a new upload.

    Returns True when a row was claimed and False when there is no row. Raises
    ``ValueError`` (a 400) for a set that is in progress.
    """
    in_progress = sorted(IN_FLUX_TEST_SET_STATUSES)
    busy = [f":busy{i}" for i in range(len(in_progress))]
    values = dict(zip(busy, in_progress))
    values[":deleting"] = DELETING_TEST_SET_STATUS
    values[":queued"] = "QUEUED"
    values[":now"] = datetime.utcnow().isoformat() + "Z"
    key = {"PK": f"testset#{test_set_id}", "SK": "metadata"}
    try:
        db_client.update_item(
            key,
            "SET #st = :deleting, statusUpdatedAt = :now",
            expression_attribute_names={"#st": "status"},
            expression_attribute_values=values,
            return_values="NONE",
            # The row the condition refused, so the message names the status that
            # decided it rather than one a re-read sees after the job has moved on.
            return_values_on_condition_check_failure="ALL_OLD",
            # A busy row with no statusUpdatedAt (other than QUEUED, which is aged
            # by createdAt) is one the reaper can never fail, written before the
            # stamp existed; refusing it would make that set undeletable for good,
            # so it is deleted as it was before this check.
            condition_expression=(
                f"attribute_exists(PK) AND (NOT (#st IN ({', '.join(busy)})) OR "
                "(attribute_not_exists(statusUpdatedAt) AND #st <> :queued))"
            ),
        )
        return True
    except DynamoDBError as e:
        if e.error_code != "ConditionalCheckFailedException":
            raise
        # The refused item normally comes back on the error. Re-read only if it
        # did not, so a missing item can never turn a busy set into "no row" and
        # let its files be deleted.
        row = e.item or db_client.get_item(key)
    # No row exists when the condition failed on attribute_exists(PK).
    if not row:
        return False
    raise ValueError(
        f"Test set '{test_set_id}' is busy ({row.get('status')}); try again when "
        "it has finished"
    )


class _ObjectsNotDeleted(RuntimeError):
    """A partial delete, described in words fit for the caller (no AWS error text)."""


def _delete_test_set_objects(test_set_bucket, test_set_id):
    """Delete every object under the set's prefix; return how many were deleted.

    Raises on the first failure, including keys ``DeleteObjects`` reports in its
    ``Errors`` list: that call answers 200 when individual keys fail, so a caller
    reading only exceptions would take a partial delete for a complete one.

    Both APIs cap at 1000 keys per call (list_objects_v2 and delete_objects), so
    both are looped: an unpaginated pass orphans every object past the first 1000.
    """
    deleted_count = 0
    continuation_token = None
    while True:
        list_kwargs = {"Bucket": test_set_bucket, "Prefix": f"{test_set_id}/"}
        if continuation_token:
            list_kwargs["ContinuationToken"] = continuation_token
        response = s3_client.list_objects_v2(**list_kwargs)

        objects_to_delete = [
            {"Key": key}
            for key in (obj.get("Key") for obj in response.get("Contents", []))
            if key
        ]
        for i in range(0, len(objects_to_delete), 1000):
            batch = objects_to_delete[i : i + 1000]
            result = s3_client.delete_objects(
                Bucket=test_set_bucket, Delete={"Objects": batch}
            )
            errors = (result or {}).get("Errors") or []
            deleted_count += len(batch) - len(errors)
            if errors:
                first = errors[0]
                raise _ObjectsNotDeleted(
                    f"{len(errors)} object(s) could not be deleted (first: "
                    f"{first.get('Key')}: {first.get('Code')})"
                )

        if not response.get("IsTruncated"):
            break
        continuation_token = response.get("NextContinuationToken")
        if not continuation_token:
            # A truncated response without a token would loop forever.
            raise _ObjectsNotDeleted(
                "the listing was truncated without a continuation token after "
                f"{deleted_count} objects"
            )
    return deleted_count


def _record_failed_deletion(test_set_id, message):
    """Leave the row in place as FAILED, saying why, so the set can be deleted again.

    Conditional on DELETING: a writer that has since replaced the row keeps it.
    """
    try:
        db_client.update_item(
            {"PK": f"testset#{test_set_id}", "SK": "metadata"},
            "SET #st = :failed, #er = :error, statusUpdatedAt = :now",
            expression_attribute_names={"#st": "status", "#er": "error"},
            expression_attribute_values={
                ":failed": "FAILED",
                ":error": message,
                ":deleting": DELETING_TEST_SET_STATUS,
                ":now": datetime.utcnow().isoformat() + "Z",
            },
            return_values="NONE",
            condition_expression="#st = :deleting",
        )
    except Exception as e:  # noqa: BLE001 - the caller reports the failure anyway
        logger.warning(f"Could not record the failed delete of {test_set_id}: {e}")


def _is_test_set_id(value):
    """Is ``value`` usable as a test set's id: one non-empty S3 path segment?

    Looser than :func:`validate_test_set_name` on purpose. A set registered from a
    folder uploaded straight to the bucket takes the folder's name as its id, which
    that check need not accept, and such a set must stay deletable. What matters
    for a delete is that ``<id>/`` names exactly one top-level folder.
    """
    return (
        isinstance(value, str)
        and bool(value.strip())
        and "/" not in value
        and value not in (".", "..")
    )


def delete_test_sets(args):
    """Delete each set's files, then its row; refuse a set a job is still writing.

    The row goes only after every object is gone. Deleting it first, or after a
    partial failure, leaves a folder with no row, which ``getTestSets`` registers
    as a user upload; a dataset deployer then finds its id taken and stops
    refreshing the set.
    """
    logger.info(f"Deleting test sets: {args['testSetIds']}")

    test_set_ids = args["testSetIds"]
    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    refused = []
    missing = []
    failed = []

    for test_set_id in test_set_ids:
        # The id becomes the S3 prefix ``<id>/`` every object of the set is deleted
        # under, so it must be one path segment: ``<set>/input`` or
        # ``<set>/versions/1`` would otherwise purge part of another set, including
        # a published version's snapshot.
        if not _is_test_set_id(test_set_id):
            logger.warning("Rejecting deleteTestSets entry %r: invalid id", test_set_id)
            refused.append(f"Invalid test set id: {test_set_id!r}")
            continue
        try:
            has_row = _claim_test_set_for_deletion(test_set_id)
        except ValueError as e:
            refused.append(str(e))
            continue
        # Only a registered set is deleted: with no row there is nothing the
        # request names, and the prefix may hold data no set owns.
        if not has_row:
            logger.warning(
                "Rejecting deleteTestSets entry %r: no such test set", test_set_id
            )
            refused.append(f"Test set '{test_set_id}' not found")
            missing.append(test_set_id)
            continue

        try:
            deleted_count = _delete_test_set_objects(test_set_bucket, test_set_id)
        except Exception as e:
            logger.error(f"Failed to delete files for test set {test_set_id}: {e}")
            # Only text composed here reaches the caller; an AWS error's own text
            # can name roles and resources (see ReportedServerError).
            reason = (
                str(e)
                if isinstance(e, _ObjectsNotDeleted)
                else "a storage request failed"
            )
            message = (
                f"Deleting stopped partway: {reason}. Some documents may remain; "
                "delete the set again."
            )
            _record_failed_deletion(test_set_id, message)
            failed.append(f"Test set '{test_set_id}': {message}")
            continue

        if deleted_count:
            logger.info(f"Deleted {deleted_count} files for test set {test_set_id}")

        # Drop the warm-container memo entry too: an id could later be reused
        # (test-set names are user-chosen), and a stale entry from a deleted
        # namesake would produce spurious signature comparisons on the new set.
        _RECONCILE_MEMO.pop(test_set_id, None)
        try:
            # Conditional on our own claim, so a row another writer has put here
            # since (a dataset deployer reclaiming its id) is not deleted with it.
            db_client.delete_item(
                {"PK": f"testset#{test_set_id}", "SK": "metadata"},
                condition_expression="#st = :deleting",
                expression_attribute_names={"#st": "status"},
                expression_attribute_values={":deleting": DELETING_TEST_SET_STATUS},
            )
        except DynamoDBError as e:
            if e.error_code != "ConditionalCheckFailedException":
                raise
            logger.warning(
                f"Test set {test_set_id} was rewritten while its files were deleted; "
                "leaving the new row in place"
            )

    deleted = len(test_set_ids) - len(refused) - len(failed)
    logger.info(f"Deleted {deleted} of {len(test_set_ids)} test sets")
    if failed:
        raise ReportedServerError(" ".join(failed + refused))
    if refused and len(refused) == len(missing):
        # Every refusal is a set that does not exist: a 404, as for a document.
        raise ResourceNotFound(" ".join(refused))
    if refused:
        raise ValueError(" ".join(refused))
    return True


def _load_test_set_records():
    """Every test set's metadata item: TypeDateIndex keys, then BatchGetItem.

    DynamoDB only, so HITL › Queue Management lists the sets without the S3
    reconcile getTestSets does for Test Studio.
    """

    # Use GSI to find testset PK/SK keys efficiently, then BatchGetItem for full records.
    # This avoids scanning the entire TrackingTable (which includes all documents).
    tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
    items = []
    try:
        from boto3.dynamodb.conditions import Key as DDBKey

        # Step 1: GSI query to get testset keys (lightweight - only projected attrs)
        gsi_items = []
        query_kwargs = {
            "IndexName": "TypeDateIndex",
            "KeyConditionExpression": DDBKey("ItemType").eq("testset"),
            "ProjectionExpression": "PK, SK",
        }
        while True:
            response = tracking_table.query(**query_kwargs)
            gsi_items.extend(response.get("Items", []))
            if "LastEvaluatedKey" not in response:
                break
            query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

        logger.info(f"GSI query found {len(gsi_items)} testset keys")

        if gsi_items:
            # Step 2: BatchGetItem to fetch full records from base table
            keys = [{"PK": item["PK"], "SK": item["SK"]} for item in gsi_items]
            # The helper chunks at 100 and retries UnprocessedKeys with backoff.
            # Dropping them would silently omit sets from the listing; if any
            # remain after its retries it raises, and the scan below runs instead.
            items = db_client.batch_get_items(keys)
            logger.info(f"BatchGetItem returned {len(items)} full testset records")
    except Exception as e:
        logger.warning(f"GSI+BatchGet failed, falling back to scan: {e}")
        items = []

    # Fallback to scan only if GSI approach failed
    if not items:
        items = db_client.scan_all(
            filter_expression="begins_with(PK, :pk) AND SK = :sk",
            expression_attribute_values={":pk": "testset#", ":sk": "metadata"},
        )
    return items


#: How long a profile read for the label check is reused by this container. A save
#: names one profile at a time and an edited class is rare mid-session, so a minute
#: saves a read per save without holding a stale schema for long.
_LABEL_SCHEMA_CONFIG_TTL_SECONDS = 60
_label_schema_configs: dict = {}


def _label_schema_config(version):
    """The merged configuration ``version`` (None: the active one), cached briefly."""
    from idp_common.config import get_config

    key = version or ""
    hit = _label_schema_configs.get(key)
    now = time.time()
    if hit and now - hit[0] < _LABEL_SCHEMA_CONFIG_TTL_SECONDS:
        return hit[1]
    config = get_config(version=version)
    _label_schema_configs[key] = (now, config)
    return config


def _profile_named_after_set(test_set_id):
    """``test_set_id`` when a Configuration Profile of that name exists, else None.

    The label check's tier between the set's declared profile and the active one, as
    in the editor's ``resolveClassConfigVersion``: the stack-managed test sets declare
    no profile and are paired with the managed profile of the same name. One key read
    on the configuration table; a failed read is treated as no such profile.
    """
    table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
    if not (table_name and test_set_id):
        return None
    try:
        item = (
            boto3.resource("dynamodb")
            .Table(table_name)
            .get_item(
                Key={"Configuration": f"Config#{test_set_id}"},
                ProjectionExpression="Configuration",
            )
            .get("Item")
        )
    except Exception as e:  # noqa: BLE001 -- the check then uses the active profile
        logger.warning(f"Could not look up a profile named after the test set: {e}")
        return None
    return test_set_id if item else None


class _ProfileOutOfScope(Exception):
    """The label check's profile is not one the writer may read; the check is skipped."""


def _label_schema_loader(event, declared):
    """``load_config`` for the label check, holding the profile to the writer's scope.

    The refusal names required fields and list bounds of the profile it loads, so a
    profile the writer may not read is not loaded: the set's own declared profile is
    governed by the set's scope, as in ``_assert_named_profile_in_scope``; any other
    (the stored label's stamp) must be in the writer's ``allowedConfigVersions``; and
    the active profile, which this check cannot name, only for an unrestricted writer.
    A scope that cannot be resolved skips the check rather than loading the profile.
    """

    def load(version):
        if not (version and version == declared):
            try:
                allowed = _caller_config_scope(event)
            except PermissionError as e:
                raise _ProfileOutOfScope(
                    "the writer's scope could not be resolved"
                ) from e
            if version is None and allowed is not None:
                raise _ProfileOutOfScope(
                    "the active profile is not checked for a scoped writer"
                )
            if version is not None and not scope_allows(allowed, version):
                raise _ProfileOutOfScope(
                    f"profile {version} is outside the writer's scope"
                )
        return _label_schema_config(version)

    return load


def _refuse_labels_that_break_schema(
    test_set_id, object_key, section_id, label, event=None, draft=False
):
    """Raise ``ValueError`` when ``label`` newly breaks its class schema.

    The ground-truth editor's save check, held on the server too
    (``idp_common.review_queues.label_structure``): a save whose labels break the class
    schema's list sizes or required fields where the stored label did not is refused,
    naming the problems, and one carrying only problems the stored label already had
    is accepted. With ``draft`` the section's current draft counts as well, since the
    editor compares with what it loaded and Process Changes sends the draft. Not checked, as in the editor, when the class
    schema cannot be read, when the stored label cannot be read, or when the profile is
    not one the writer may read (``_label_schema_loader``).
    """
    from idp_common.review_queues.label_structure import check_labels
    from idp_common.review_queues.testset_labels import SECTION_ID_RE

    if label is None or not os.environ.get("CONFIGURATION_TABLE_NAME"):
        return
    # A malformed id is the write's to refuse; it must not reach an S3 key here first.
    if not SECTION_ID_RE.fullmatch(section_id or ""):
        return

    try:
        stored = _labels().read_label(test_set_id, object_key, section_id)
    except Exception as e:  # noqa: BLE001 -- without the baseline nothing can be called new
        logger.warning(
            f"Could not read the stored label, so the save is not checked: {e}"
        )
        return
    earlier = []
    if draft:
        earlier = _current_draft(test_set_id, object_key, section_id)
        if earlier is None:
            return
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"}) or {}
    # The set's own profile, whichever tier records it (a declared configVersion, a
    # bound one, or the drafting run's), as _assert_named_profile_in_scope resolves it.
    declared = _resolve_set_config_version(test_set_id, meta)[0] if meta else None
    # Failing that, a profile named after the set, as the editor chooses. It is not the
    # set's declaration, so the loader holds it to the writer's scope, as the editor
    # offers it only when it is in the caller's scope-filtered profile list.
    profile = declared or _profile_named_after_set(test_set_id)
    refusal = check_labels(
        label,
        stored,
        declared_config_version=profile,
        load_config=_label_schema_loader(event, declared),
        also_before=earlier,
    )
    if refusal:
        raise ValueError(f"LABELS_BREAK_SCHEMA: {refusal}")


def _current_draft(test_set_id, object_key, section_id):
    """``[draft]`` for the section's current draft, ``[]`` when it has none, or None
    when it cannot be read (the check is then skipped, as for the stored label)."""
    try:
        drafts = _labels().drafts(test_set_id, object_key)
        found = next((d for d in drafts if d.section_id == section_id), None)
        if found is None:
            return []
        body = s3_client.get_object(
            Bucket=os.environ["TEST_SET_BUCKET"], Key=found.s3_key
        )
        return [json.loads(body["Body"].read())]
    except Exception as e:  # noqa: BLE001 -- an unread draft is no baseline
        logger.warning(
            f"Could not read the section's draft, so the save is not checked: {e}"
        )
        return None


def save_test_set_document_section(args, event=None):
    """Save (or, without ``data``, confirm) one section's labels of a test-set document.

    For documents with no review copy, which ``completeSectionReview`` cannot reach:
    authored ground truth, or labels written straight to the set. The label is
    stamped reviewed-human with the caller's identity from the verified token, the
    document's summary is refreshed, and once every section is reviewed the
    assignment ends. The handler has already checked set scope and the assignee.
    """
    test_set_id = args.get("testSetId") or ""
    object_key = args.get("objectKey") or ""
    section_id = str(args.get("sectionId") or "")
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not object_key or ".." in object_key or object_key.startswith("/"):
        raise ValueError("Invalid object key")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", section_id):
        raise ValueError("Invalid section id")
    bucket = os.environ["TEST_SET_BUCKET"]
    raw = args.get("data")
    label = None
    if raw is not None:
        if (
            len(raw if isinstance(raw, str) else json.dumps(raw))
            > MAX_SECTION_LABEL_BYTES
        ):
            raise ValueError("The section labels are too large")
        label = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(label, dict):
            raise ValueError("data must be a JSON object")
        # Process Changes sends a section's draft here, which is what the editor
        # compared against, so the draft is a baseline on this path too.
        _refuse_labels_that_break_schema(
            test_set_id, object_key, section_id, label, event=event, draft=True
        )
    caller = (caller_email(event) or "").lower()
    # The one reviewed-label writer: provenance, field diffs, the curve observations,
    # and the section's draft deleted.
    try:
        _labels().write_reviewed(
            test_set_id,
            object_key,
            section_id,
            label,
            editor=_caller_editor(event),
            source="test-set-annotation"
            if raw is not None
            else "test-set-confirmation",
            require_existing=True,
            skip_if_reviewed=False,
        )
    except ReviewItemNotFound:
        raise ResourceNotFound(
            f"Section {section_id} of '{object_key}' has no labels"
        ) from None
    summary = summarize_document(s3_client, bucket, test_set_id, object_key)
    store = _doc_store()
    store.upsert_summary(test_set_id, summary)
    reviewed = summary.get("labelSource") == LABEL_SOURCE_HUMAN
    if reviewed:
        store.mark_reviewed(test_set_id, object_key)
        store_assigned_count(_get_tracking_table(), store, test_set_id)
        _store_queue_counts(
            test_set_id, sum(1 for d in store.list(test_set_id) if d["reviewed"])
        )
    logger.info(
        f"saveTestSetDocumentSection {test_set_id}/{object_key}#{section_id} by {caller}"
    )
    return {
        "testSetId": test_set_id,
        "objectKey": object_key,
        "sectionId": section_id,
        "reviewed": reviewed,
    }


def save_test_set_document_section_draft(args, event=None):
    """Save one section's edits of a test-set document as a draft.

    A draft is not reviewed and starts nothing: the label, the document's summary,
    the queue counts and the confidence curve are unchanged until Process Changes
    applies it (through saveTestSetDocumentSection or completeSectionReview). The
    handler has already checked set scope, the assignee and the Author rule.
    """
    test_set_id = args.get("testSetId") or ""
    object_key = args.get("objectKey") or ""
    section_id = str(args.get("sectionId") or "")
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not object_key or ".." in object_key or object_key.startswith("/"):
        raise ValueError("Invalid object key")
    raw = args.get("data")
    if raw is None:
        raise ValueError("data is required")
    if len(raw if isinstance(raw, str) else json.dumps(raw)) > MAX_SECTION_LABEL_BYTES:
        raise ValueError("DRAFT_TOO_LARGE: the section's edits are too large")
    data = json.loads(raw) if isinstance(raw, str) else raw
    if isinstance(data, dict):
        _refuse_labels_that_break_schema(
            test_set_id, object_key, section_id, data, event=event, draft=True
        )
    base_revision = args.get("baseRevision")
    try:
        draft = _labels().save_draft(
            test_set_id,
            object_key,
            section_id,
            data,
            int(base_revision) if base_revision is not None else None,
            editor=_caller_editor(event),
        )
    except (ReviewConflict, ReviewValidationError) as e:
        raise ValueError(str(e)) from None
    except ReviewItemNotFound as e:
        raise ResourceNotFound(str(e)) from None
    logger.info(
        f"saveTestSetDocumentSectionDraft {test_set_id}/{object_key}#{section_id} "
        f"revision {draft.revision}"
    )
    return draft.view(os.environ["TEST_SET_BUCKET"])


def release_test_set_document(args, event=None):
    """Hand a test-set document back to its queue without reviewing it (Release).

    The caller's assignment ends, so the document leaves their Tasks and goes back
    to the queue unassigned, where another Annotator can claim it. It is not
    completed: its labels are untouched and it still counts as remaining. The
    handler has already checked set scope and the assignee.
    """
    test_set_id = args.get("testSetId") or ""
    object_key = args.get("objectKey") or ""
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not object_key or ".." in object_key or object_key.startswith("/"):
        raise ValueError("Invalid object key")
    reason = args.get("reason")
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if reason not in _release_reasons(meta or {}):
        raise ValueError(
            "REASON_REQUIRED: choose a release reason from this test set's queue "
            "settings"
        )
    note = (args.get("reviewNote") or "").strip()[:MAX_SKIP_NOTE] or None
    caller = (caller_email(event) or "").lower()
    store = _doc_store()
    store.unassign(
        test_set_id,
        object_key,
        skip={
            "by": caller,
            "at": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
            **({"note": note} if note else {}),
        },
    )
    store_assigned_count(_get_tracking_table(), store, test_set_id)
    logger.info(f"releaseTestSetDocument {test_set_id}/{object_key} by {caller}")
    return {"testSetId": test_set_id, "objectKey": object_key, "released": True}


def claim_test_set_document(args, event=None):
    """An Annotator takes a document of a set whose queue lists them.

    The document must be unassigned and not yet reviewed. It is assigned to the
    caller exactly as an Admin assignment would (no expiry; the set's time limit
    schedules a reminder), so it appears in their Home › Tasks.
    """
    test_set_id = args.get("testSetId") or ""
    object_key = args.get("objectKey") or ""
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if not object_key or ".." in object_key or object_key.startswith("/"):
        raise ValueError("Invalid object key")
    caller = (caller_email(event) or "").lower()
    if not caller or not _caller_in_groups(event, (ANNOTATOR_GROUP,)):
        logger.warning("Rejecting claimTestSetDocument: caller is not an Annotator")
        raise PermissionError("NOT_ELIGIBLE: only Annotators take test-set documents")
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")
    # An Annotator works only the sets whose queue lists them.
    if caller not in _queue_annotators(meta):
        logger.warning(
            "Rejecting claimTestSetDocument: caller isn't listed on the queue"
        )
        raise PermissionError("NOT_ELIGIBLE: you aren't listed on this queue")
    store = _doc_store()
    if store.get(test_set_id, object_key) is None:
        _refresh_summary(test_set_id, object_key)
    doc = store.assign(
        test_set_id,
        object_key,
        caller,
        assigned_by=caller,
        time_limit=time_limit_minutes(meta),
        only_if_unassigned=True,
    )
    store_assigned_count(_get_tracking_table(), store, test_set_id)
    logger.info(f"claimTestSetDocument {test_set_id}/{object_key} by {caller}")
    return {
        "testSetId": doc["testSetId"],
        "objectKey": doc["objectKey"],
        "assignedTo": doc.get("assignedTo"),
        "assignedAt": doc.get("assignedAt"),
    }


#: Test Studio queue settings kept on the set's metadata item.
_QUEUE_SETTING_ATTRS = {
    "description": "QueueDescription",
    "priority": "QueuePriority",
    "timeLimitMinutes": "TimeLimitMinutes",
    "eligibleAnnotators": "QueueEligibleAnnotators",
    "checklist": "QueueChecklist",
    # Stored under its earlier name (Skip was renamed Release): renaming the
    # attribute would need a data migration.
    "releaseReasons": "QueueSkipReasons",
}

#: Longest skip note kept, the review queues' note limit.
MAX_SKIP_NOTE = 1000


def _release_reasons(item):
    """The set's release reasons: its own list, or the review queues' defaults."""
    return [str(r) for r in (item.get("QueueSkipReasons") or DEFAULT_RELEASE_REASONS)]


def _queue_settings_view(item):
    return {
        "description": item.get("QueueDescription") or None,
        "priority": _as_int(item.get("QueuePriority")),
        "claimLeaseMinutes": time_limit_minutes(item),
        "eligibleAnnotators": [
            str(e) for e in (item.get("QueueEligibleAnnotators") or [])
        ],
        "checklist": [str(c) for c in (item.get("QueueChecklist") or [])],
        "releaseReasons": _release_reasons(item),
    }


def update_test_set_queue(args):
    """Admin: a test set's queue settings (HITL › Queue Management › Settings).

    Description, priority (0-100), the reminder time limit, the Annotators who work
    the queue (empty: none, only Admins) and an advisory checklist. Each newly listed
    Annotator is given access to the set (``allowedTestSets``), as an assignment does,
    so they can open it from Home › Queues.
    """
    data = args.get("input") or {}
    test_set_id = data.get("testSetId") or ""
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not meta:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")
    values = {}
    added = []
    if "description" in data:
        values["description"] = str(data.get("description") or "").strip()[:300]
    if data.get("priority") is not None:
        priority = int(data["priority"])
        if not 0 <= priority <= 100:
            raise ValueError("priority must be 0-100")
        values["priority"] = priority
    if data.get("timeLimitMinutes") is not None:
        values["timeLimitMinutes"] = validate_time_limit(data["timeLimitMinutes"])
    if "eligibleAnnotators" in data:
        emails = []
        for raw in data.get("eligibleAnnotators") or []:
            email = str(raw).strip().lower()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                raise ValueError("eligibleAnnotators must contain email addresses")
            if email not in emails:
                emails.append(email)
        if len(emails) > 200:
            raise ValueError("eligibleAnnotators lists at most 200 Annotators")
        values["eligibleAnnotators"] = emails
        added = [e for e in emails if e not in _queue_annotators(meta)]
    if "checklist" in data:
        items = [
            str(c).strip()[:200] for c in data.get("checklist") or [] if str(c).strip()
        ]
        if len(items) > 20:
            raise ValueError("checklist has at most 20 items")
        values["checklist"] = items
    if data.get("releaseReasons"):
        reasons = list(
            dict.fromkeys(
                str(r).strip()[:200] for r in data["releaseReasons"] if str(r).strip()
            )
        )
        if not reasons or len(reasons) > 20:
            raise ValueError("releaseReasons lists 1 to 20 reasons")
        values["releaseReasons"] = reasons
    if not values:
        raise ValueError("Nothing to update")
    # Before the write, so a listed user who isn't an Annotator refuses the save.
    new_list = {"QueueEligibleAnnotators": values.get("eligibleAnnotators") or []}
    for email in added:
        _grant_test_set_to_annotator(email, test_set_id, new_list)
    names = {f"#a{i}": _QUEUE_SETTING_ATTRS[k] for i, k in enumerate(values)}
    exprs = {f":v{i}": v for i, v in enumerate(values.values())}
    db_client.update_item(
        key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
        update_expression="SET "
        + ", ".join(f"#a{i} = :v{i}" for i in range(len(values))),
        expression_attribute_names=names,
        expression_attribute_values=exprs,
        return_values="NONE",
    )
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    return {"testSetId": test_set_id, **_queue_settings_view(meta or {})}


def list_test_set_queues(event=None):
    """Test Studio queues: every set for an Admin (Review Studio › Review Management),
    and for an Annotator only the sets whose queue lists them (Home › Queues).

    One read of the sets' metadata items, which carry the counts kept by the
    background summary build, assignments and completed reviews. No S3 reads, and no
    per-set queue reads, so the list appears at once. Sets with no summaries yet are
    queued for a background build.
    """
    caller = (caller_email(event) or "").lower() if event else ""
    only_listed = bool(event and event.get("identity")) and not _caller_in_groups(
        event, ("Admin",)
    )
    out = []
    for item in _load_test_set_records():
        test_set_id = item.get("id") or str(item.get("PK", "")).replace("testset#", "")
        if not test_set_id:
            continue
        if only_listed and caller not in _queue_annotators(item):
            continue
        status, _count = _ensure_summaries(test_set_id, item)
        out.append(
            {
                "id": test_set_id,
                "name": item.get("name") or test_set_id,
                "status": item.get("status"),
                "fileCount": _as_int(item.get("fileCount")),
                "reviewedDocs": _as_int(item.get("QueueReviewedDocs")),
                "pendingDocs": _as_int(item.get("QueuePendingDocs")),
                "assignedDocs": _as_int(item.get("QueueAssignedDocs")),
                "inProgressDocs": _as_int(item.get("QueueInProgressDocs")),
                "annotators": _as_int(item.get("QueueAnnotators")),
                "summaryStatus": status,
                **_queue_settings_view(item),
                "queueCountsAt": item.get("QueueCountsAt"),
                "updatedAt": item.get("updatedAt") or item.get("createdAt"),
            }
        )
    return out


def get_test_sets():
    logger.info("Retrieving all test sets and scanning for direct uploads")
    items = _load_test_set_records()

    existing_test_sets = {}
    result = []

    # Sets that gained ground truth after registration still say "unlabeled"; see
    # _reconcile_label_state. Done before building the response so the repair is
    # visible on the same call that discovers it.
    _reconcile_label_state(items)
    # A non-terminal status whose owning job has disappeared would otherwise show as a
    # permanent spinner; see _reap_abandoned_test_sets.
    _reap_abandoned_test_sets(items)

    for item in items:
        # GSI projection may not include 'id' - derive from PK if needed
        test_set_id = item.get("id") or item.get("PK", "").replace("testset#", "")
        existing_test_sets[test_set_id] = item
        result.append(
            {
                "id": test_set_id,
                "name": item["name"],
                "description": item.get("description", ""),
                "filePattern": item.get("filePattern", ""),
                "fileCount": item.get(
                    "fileCount"
                ),  # Returns None if attribute doesn't exist
                "source": item.get(
                    "source"
                ),  # 'uploaded' | 'synthetic'; None for pre-existing records
                "latestVersion": item.get(
                    "latestVersion"
                ),  # highest published version (None if never published)
                "activeReference": item.get(
                    "activeReference"
                ),  # version scoring runs compare against
                "labelState": item.get(
                    "labelState"
                ),  # 'unlabeled' | 'draft' | 'labeled'; None for pre-existing records
                "labelJobId": item.get("labelJobId"),
                "labelJobStatus": item.get("labelJobStatus"),
                "status": item.get("status"),
                "createdAt": item["createdAt"],
                # Set by _reconcile_test_set_tracking_entry when direct-S3
                # edits are detected; absent on rows that predate reconcile.
                "updatedAt": item.get("updatedAt"),
                "error": item.get(
                    "error"
                ),  # Include error message for failed test sets
                "documentClassType": item.get("documentClassType"),
                # Optional preselected config version. Absent for the stack-managed
                # benchmark sets, which rely on the id==version-name convention.
                "configVersion": item.get("configVersion"),
                # Annotation progress stored by getAnnotationQueue and
                # completeSectionReview; absent until the set's queue is first opened.
                "reviewedDocs": _as_int(item.get("QueueReviewedDocs")),
                "claimLeaseMinutes": time_limit_minutes(item),
                "queueCountsAt": item.get("QueueCountsAt"),
                # Listing the sets also backfills any set whose queue summaries
                # are missing, in the background (one SQS message per set).
                "summaryStatus": _ensure_summaries(test_set_id, item)[0],
            }
        )
    # Scan TestSetBucket for direct uploads
    try:
        test_set_bucket = os.environ["TEST_SET_BUCKET"]

        # Track which test sets still exist in S3
        s3_test_sets = set()

        # List all top-level prefixes (potential test sets)
        paginator = s3_client.get_paginator("list_objects_v2")
        page_iterator = paginator.paginate(Bucket=test_set_bucket, Delimiter="/")

        # Per-request reconcile budget. Cold-container invocations pay 2
        # paginated list_objects_v2 + 1 HeadObject per registered prefix
        # before the warm-container memo kicks in, and this resolver runs
        # under a 60 s timeout with 1024 MB. Cap the work here the same way
        # ``_reconcile_label_state`` caps its own probes (25 / 5 s) — the
        # remainder is picked up by the next poll, which is what the memo
        # is designed for. The listing paths do NOT skip on this budget;
        # only the reconcile-vs-S3 probes are bounded.
        reconcile_probes = 0
        reconcile_deadline = time.monotonic() + RECONCILE_PROBE_BUDGET_SECONDS

        for page in page_iterator:
            # Check common prefixes (folders)
            for prefix_info in page.get("CommonPrefixes", []):
                prefix = prefix_info["Prefix"].rstrip("/")
                s3_test_sets.add(prefix)

                # Already-registered folders: reconcile in place. Skipping here
                # (as the original code did) leaves fileCount and status stale
                # forever when a user drops more files into `<prefix>/input/`
                # directly in S3 — no S3 notification fires for that, so this
                # lazy scan is the only chance to refresh the DDB row.
                if prefix in existing_test_sets:
                    existing_row = existing_test_sets[prefix]
                    # Memo check BEFORE the budget gate so a warm container
                    # serving > MAX_RECONCILE_PROBES sets doesn't lock out the
                    # alphabetically-later ones. Memo hits are O(1) dict
                    # lookups with no S3 traffic — the budget exists to cap
                    # S3 work, not cheap in-process checks. Without this, on
                    # a stack of 30 sets the first 25 would eat the budget on
                    # every warm poll (all memo hits, no work) and sets 26-30
                    # would never be visited by reconcile until cold start.
                    if _within_reconcile_ttl(
                        prefix, existing_row.get("contentSignature")
                    ):
                        continue
                    # Budget exhausted? Skip the reconcile — the row keeps its
                    # last-known values on this response, and the next poll's
                    # warm-container memo takes the fast path for anything we
                    # already visited this pass.
                    if (
                        reconcile_probes >= MAX_RECONCILE_PROBES
                        or time.monotonic() > reconcile_deadline
                    ):
                        continue
                    reconcile_probes += 1
                    reconciled = _reconcile_test_set_tracking_entry(
                        s3_client,
                        test_set_bucket,
                        prefix,
                        existing_row,
                    )
                    if reconciled is not None:
                        # Refresh the in-memory row + the result entry we
                        # already appended for this test set.
                        existing_test_sets[prefix] = reconciled
                        for entry in result:
                            if entry["id"] == prefix:
                                entry["fileCount"] = reconciled.get("fileCount")
                                entry["status"] = reconciled.get("status")
                                entry["labelState"] = reconciled.get("labelState")
                                entry["source"] = reconciled.get("source")
                                entry["error"] = reconciled.get("error")
                                entry["updatedAt"] = reconciled.get("updatedAt")
                                break
                    continue

                # Check if this looks like a test set (has an input/ folder)
                if _is_valid_test_set_structure(s3_client, test_set_bucket, prefix):
                    logger.info(f"Found direct upload test set: {prefix}")

                    # Get creation timestamp from first file in the test set
                    created_at = _get_test_set_creation_time(
                        s3_client, test_set_bucket, prefix
                    )

                    # A set with no baseline is valid-but-unlabeled, so it registers
                    # and can be draft-labeled rather than being marked FAILED.
                    validation_result = _validate_test_set_files(
                        s3_client, test_set_bucket, prefix, allow_unlabeled=True
                    )

                    # A transient S3 failure in the validator returns a sentinel
                    # (input_count=0, valid=False, labeled=False) that would look
                    # exactly like a broken empty folder. Registering the row
                    # with that would write a FAILED entry with poisoned state
                    # and leave the UI showing a fake failure. Skip this
                    # prefix on this pass; the next getTestSets will retry
                    # once S3 recovers.
                    if validation_result.get("validation_failed"):
                        logger.warning(
                            f"Skipping first-discovery registration for {prefix}: "
                            f"validator failed transiently "
                            f"({validation_result.get('error')})."
                        )
                        continue

                    # Source: synthetic generator drops a '.source' marker; otherwise a user upload
                    source = _get_test_set_source(s3_client, test_set_bucket, prefix)

                    # Create tracking entry
                    status = "COMPLETED" if validation_result["valid"] else "FAILED"
                    error_message = validation_result.get("error")
                    label_state = (
                        "labeled" if validation_result.get("labeled") else "unlabeled"
                    )

                    # Store the full contentSignature (base + src marker) in
                    # the exact same format reconcile compares against, so a
                    # newly-discovered folder does not force one wasted full
                    # reconcile on the very next poll to normalise it.
                    # If the marker check failed transiently (source is None),
                    # skip the signature — reconcile will fill it in later,
                    # rather than writing a poisoned literal ``|src=None``.
                    content_signature = (
                        _compute_content_signature(
                            validation_result.get("signature", ""), source
                        )
                        if source is not None
                        else None
                    )

                    registered = _create_test_set_tracking_entry(
                        prefix,
                        prefix,  # Use prefix as name
                        validation_result["input_count"],
                        status,
                        error_message,
                        created_at,
                        source,
                        label_state,
                        content_signature,
                    )
                    if not registered:
                        # A create took the id during this scan; its row, not this
                        # discovery-shaped one, is what the next poll reports.
                        continue

                    # Add to results
                    result.append(
                        {
                            "id": prefix,
                            "name": prefix,
                            "description": "",  # Direct uploads don't have descriptions
                            "filePattern": "",
                            "fileCount": validation_result["input_count"],
                            "source": source,
                            "labelState": label_state,
                            "status": status,
                            "createdAt": created_at,
                            "documentClassType": None,
                        }
                    )

                    logger.info(
                        f"Registered direct upload test set {prefix} with status {status}"
                    )

        # Check for deleted test sets (exist in DynamoDB but not in S3)
        # Only delete old FAILED test sets or any COMPLETED test sets
        deleted_test_sets = [
            test_set_id
            for test_set_id, test_set_item in existing_test_sets.items()
            if test_set_id not in s3_test_sets
            and _is_orphan_to_remove(test_set_id, test_set_item)
        ]

        # Delete orphaned test sets from DynamoDB
        for test_set_id in deleted_test_sets:
            try:
                db_client.delete_item(
                    {"PK": f"testset#{test_set_id}", "SK": "metadata"}
                )
                logger.info(f"Deleted orphaned test set from DynamoDB: {test_set_id}")

                # Drop the warm-container memo entry — an id could be reused
                # later (test-set names are user-chosen), and a stale entry
                # from a deleted namesake would produce spurious signature
                # matches on the new set.
                _RECONCILE_MEMO.pop(test_set_id, None)

                # Remove from result list
                result = [item for item in result if item["id"] != test_set_id]

            except Exception as e:
                logger.error(
                    f"Failed to delete orphaned test set {test_set_id}: {str(e)}"
                )

    except Exception as e:
        logger.error(f"Error scanning for direct uploads: {str(e)}")

    logger.info(f"Returning {len(result)} test sets")
    return result


# A FAILED set whose folder is missing is removed only once it is this old, so a set
# that failed moments ago stays listed long enough for its error to be read.
FAILED_ORPHAN_MIN_AGE_HOURS = 1


def _is_orphan_to_remove(test_set_id, item):
    """Whether a row whose S3 folder is gone should be deleted by getTestSets.

    COMPLETED rows go at any age, as do DELETING ones (a delete that stopped after its
    files were gone, and so before it could remove the row). FAILED rows go once their
    ``createdAt`` is older than FAILED_ORPHAN_MIN_AGE_HOURS; a FAILED row whose
    ``createdAt`` cannot be read is kept, because its age is unknown.

    Never raises: this runs over every row on the stack, and one record it cannot read
    must not stop the rows after it from being cleaned up.
    """
    try:
        status = item.get("status")
        if status in ("COMPLETED", DELETING_TEST_SET_STATUS):
            return True
        if status != "FAILED":
            return False
        created_at = _parse_utc_timestamp(item.get("createdAt"))
        if created_at is None:
            logger.warning(
                f"Keeping orphaned FAILED test set {test_set_id}: its createdAt "
                f"{item.get('createdAt')!r} cannot be read, so its age is unknown"
            )
            return False
        age = datetime.now(timezone.utc) - created_at
        return age.total_seconds() >= FAILED_ORPHAN_MIN_AGE_HOURS * 3600
    except Exception as e:  # noqa: BLE001 — one unreadable row must not stop the rest
        logger.warning(f"Skipping orphan check for test set {test_set_id}: {e}")
        return False


#: The operation getTestSetDocuments' page tokens are sealed for (idp_common.page_tokens).
_DOCUMENTS_PAGING_OPERATION = "getTestSetDocuments"
#: The principal a token is bound to when the event carries no verified claims.
_DIRECT_INVOKE_PRINCIPAL = "iam:direct-invoke"


def _documents_token_listing(args):
    """The arguments that select the listing a getTestSetDocuments token pages.

    Normalised the way ``get_test_set_documents`` reads them: `search` is stripped,
    and ignored when `objectKey` is given.
    """
    object_key = args.get("objectKey") or ""
    search = "" if object_key else (args.get("search") or "").strip()
    return {
        "testSetId": args.get("testSetId") or "",
        "objectKey": object_key,
        "search": search,
    }


def get_test_set_documents_page(event):
    """``getTestSetDocuments`` for an API caller, with its page token sealed.

    The position a page ends at (an S3 continuation token, or an offset into a
    search's matches) is sealed with :mod:`idp_common.page_tokens` and bound to the
    caller, the test set, the `objectKey` and the search, for one hour. A token that
    is not one of these, including the encoded format this listing issued before,
    is refused with ``BAD_CURSOR`` before S3 is called.
    """
    args = dict(event.get("arguments") or {})
    claims = (event.get("identity") or {}).get("claims") or {}
    principal = page_tokens.principal_from_claims(claims) or _DIRECT_INVOKE_PRINCIPAL
    listing = _documents_token_listing(args)
    token = args.get("nextToken")
    position = None
    if token:
        try:
            sealed = page_tokens.unseal(
                token,
                operation=_DOCUMENTS_PAGING_OPERATION,
                principal=principal,
                listing=listing,
            )
        except page_tokens.PageTokenRefused:
            raise ValueError(PAGE_CURSOR_REFUSAL) from None
        position = sealed.get("t")
        if not isinstance(position, str) or not position:
            logger.warning(
                "Rejecting page token: operation=%s reason=unreadable",
                _DOCUMENTS_PAGING_OPERATION,
            )
            raise ValueError(PAGE_CURSOR_REFUSAL)
    args["nextToken"] = position
    result = get_test_set_documents(args)
    if result.get("nextToken"):
        result["nextToken"] = page_tokens.seal(
            {"t": result["nextToken"]},
            operation=_DOCUMENTS_PAGING_OPERATION,
            principal=principal,
            listing=listing,
        )
    return result


def get_test_set_documents(args, deadline=None):
    """List the documents in a test set with their baseline (ground truth) sections.

    Paginated over the set's `input/` prefix. `nextToken` here is the raw position:
    the S3 continuation token, or an offset into a search's matches. Callers inside
    this resolver pass back what the previous page returned; an API caller only
    ever sees it sealed, through ``get_test_set_documents_page``. For each page of
    input files, the whole `baseline/` prefix is listed once (bulk) and section
    result.json keys are matched to their document in memory — one extra LIST per
    page regardless of page size, and it handles nested input file names.

    `search` is matched against every document in the set rather than against the
    page, because the page is the thing the caller cannot see past: a table that
    filtered its own 50 rows reported "no results" for documents that were in the
    set two pages along. See ``_search_test_set_documents``.

    ``deadline`` is for internal callers sampling the set under a time budget. When
    it passes mid-page, the page is cut to the leading documents none of whose
    sections it skipped, and ``nextToken`` is ``None``, since resuming from the uncut
    page's token would skip the documents dropped from it.
    """
    test_set_id = args["testSetId"]
    limit = args.get("limit") or 100
    next_token = args.get("nextToken")
    # Optional exact-match filter, so a deep-linked document detail page does not
    # page through the whole set.
    object_key = args.get("objectKey")
    # Optional case-insensitive substring over the set's document names, for a
    # search box. Ignored when `objectKey` is given, which is already the narrower
    # of the two.
    search = (args.get("search") or "").strip()

    # The id is derived from a validated name, so it must satisfy the same charset.
    # This also rejects '/' and '..', which could traverse outside the S3 prefix.
    if not validate_test_set_name(test_set_id):
        raise ValueError("Invalid test set id")
    if object_key and ".." in object_key:
        raise ValueError("Invalid object key")
    # No document name approaches this, so a longer search is not a search. Bounded
    # because the value is echoed into the log line below, and because an
    # unbounded one is the only input here whose size a caller chooses freely.
    #
    # ValueError, not Exception: an over-long search is a malformed request, and
    # #1304 made that distinction load-bearing — a bare Exception is answered as a
    # 500, which reports a caller's bad input as a server fault.
    if len(search) > _SEARCH_MAX_LENGTH:
        raise ValueError("Search text is too long")
    limit = max(1, min(int(limit), 1000))

    item = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if not item:
        raise ResourceNotFound(f"Test set '{test_set_id}' not found")

    test_set_bucket = os.environ["TEST_SET_BUCKET"]
    input_prefix = f"{test_set_id}/input/"

    match_count = None
    search_truncated = None
    if search and not object_key:
        documents, response_next_token, match_count, search_truncated = (
            _search_test_set_documents(
                test_set_bucket, input_prefix, search, limit, next_token
            )
        )
    else:
        # A token minted under a search is an offset into *that* search's matches
        # and means nothing without it. Refused here rather than handed to S3,
        # which would reject it as an opaque InvalidArgument and surface as
        # "Failed to load test set documents" with no indication of why.
        if next_token and next_token.startswith(_SEARCH_OFFSET_PREFIX):
            raise ValueError("Invalid pagination token without a search")
        list_prefix = f"{input_prefix}{object_key}" if object_key else input_prefix
        list_kwargs = {
            "Bucket": test_set_bucket,
            # The objectKey equality check below drops same-prefix siblings.
            "Prefix": list_prefix,
            "MaxKeys": limit,
        }
        if next_token:
            # S3's continuation token, as this listing returned it. An API caller's
            # token was sealed for this listing and opened by
            # get_test_set_documents_page, so it is never one the caller wrote.
            list_kwargs["ContinuationToken"] = next_token
        response = s3_client.list_objects_v2(**list_kwargs)

        documents = []
        for obj in response.get("Contents", []):
            key = obj["Key"]
            if key.endswith("/"):
                continue  # skip folder placeholder objects
            relative_name = key[len(input_prefix) :]
            if object_key and relative_name != object_key:
                continue
            documents.append(_document_row(obj, relative_name))
        response_next_token = response.get("NextContinuationToken")

    if documents:
        # Baseline layout: <id>/baseline/<relative_name>/sections/<n>/result.json,
        # listed once for the page and matched to its documents in memory.
        sections = list_baseline_sections(
            s3_client, test_set_bucket, test_set_id, object_key=object_key
        )
        for doc in documents:
            doc["sections"] = sections.get(doc["objectKey"], [])

        complete = _attach_label_metadata(test_set_bucket, documents, deadline)
        if complete < len(documents):
            logger.warning(
                f"getTestSetDocuments({test_set_id}): time budget reached after "
                f"reading {complete} of {len(documents)} document(s) on this page; "
                "returning those"
            )
            documents = documents[:complete]
            response_next_token = None

    result = {
        "documents": documents,
        "nextToken": response_next_token,
        # The set's whole size, not this page's. A paginated response that reports
        # only what it returned leaves the caller counting the page and calling it
        # the total: the UI showed "Documents (50)" and offered to "Label 50
        # document(s)" for a 100-document set, then labeled all 100 — because
        # select-all sends no objectKeys and the server walks the set itself.
        # Read from the stored counter already fetched above, so this is O(1) and
        # stays O(1) as sets grow.
        "totalCount": _as_int(item.get("fileCount")) or 0,
        # Surfaced for the same reason as totalCount: the set's own page holds no
        # set-level row, and getTestSets is Admin-or-Author and not side-effect free,
        # so a control on that page that must not act on a set still being written
        # (publishing a version) has nothing else to read. Free here — the metadata
        # row is already in hand.
        "status": item.get("status"),
        # Both `None` unless a search ran, so a caller can tell "no search" from
        # "a search that matched nothing".
        "matchCount": match_count,
        "searchTruncated": search_truncated,
    }

    # Surfaced so a page load resumes polling an in-flight job. Labels are harvested
    # on read, so a job that nothing polls stays RUNNING forever.
    meta = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})
    if meta and meta.get("labelJobStatus") == "RUNNING" and meta.get("labelJobId"):
        result["activeLabelJobId"] = meta["labelJobId"]

    logger.info(
        f"getTestSetDocuments({test_set_id}): {len(documents)} documents"
        # !r rather than the bare value: this is caller-supplied text, and repr
        # escapes the newlines that would otherwise let it forge log lines.
        f"{f' matching {search!r} ({match_count} in the set)' if match_count is not None else ''}"
        f"{' (more available)' if result['nextToken'] else ''}"
    )
    return result


def _document_row(obj, relative_name):
    """One listing row for an S3 input object, before sections are attached."""
    return {
        "objectKey": relative_name,
        "inputKey": obj["Key"],
        "size": obj.get("Size"),
        "lastModified": obj["LastModified"].isoformat(),
        "sections": [],
    }


# How many S3 keys one search will read before it stops and says so. At the page
# size below that is 50 **sequential** LIST calls at the worst case — not free, and
# the reason there is a budget at all rather than an unbounded walk; the bound is
# well above any test set this has been built for, so the worst case is not the
# ordinary one. Past it the returned page is still correct; `matchCount` becomes a
# lower bound and `searchTruncated` says that it is.
#
# Note which direction the cost runs: a broad needle is *slower* to answer than a
# narrow one, because every row the page returns costs one S3 GET per baseline
# section in ``_attach_label_metadata`` while matching itself only reads key names.
# If that is ever reported as a bug, this is why.
_SEARCH_SCAN_KEY_BUDGET = 50_000

# Keys per LIST call: S3's maximum, and the paginator's default. Named because the
# budget above can only be honoured at this granularity, so the two belong
# together rather than one of them being whatever default happens to be in force.
_SEARCH_SCAN_PAGE_SIZE = 1000

# Longest accepted `search`. S3 keys cap at 1024 bytes and a document name is a
# fraction of that, so this is well clear of any real search while keeping the
# value a bounded quantity.
_SEARCH_MAX_LENGTH = 256

# Search pages are an offset into the matches, not an S3 continuation token, and
# the prefix is what keeps the two kinds of `nextToken` from being replayed as
# each other. A continuation token resumes at a LIST page boundary: a 1000-key
# page holding more than `limit` matches would lose every match after the first
# `limit`, silently, which is the same class of bug as filtering one page.
#
# Named OFFSET rather than TOKEN, and it has to stay that way: Bandit's B105
# matches an identifier's *name* against a password wordlist, which `TOKEN` is in,
# so a module-level string assigned to such a name is a finding. SRT promotes
# B105 to HIGH unconditionally and the test-code scope decision does not reach
# this file — it is a Lambda deployment artifact — so the name alone blocks the
# security gate, for a six-character constant that is not a credential.
_SEARCH_OFFSET_PREFIX = "match:"


def _search_test_set_documents(bucket, input_prefix, search, limit, next_token):
    """Find the documents in a set whose name contains `search`, at any page depth.

    Returns ``(documents, next_token, match_count, truncated)``.

    S3 has no substring match, so the set's `input/` prefix is listed in full and
    matched here. Only key *names* are read — no GET per document — so a search
    costs one LIST per 1000 keys and hands back a page of at most `limit`
    documents, which is what keeps the expensive part of this listing (the
    per-section reads in ``_attach_label_metadata``) proportional to the page
    rather than to the set.

    `search` is never used as an S3 `Prefix`, so it needs no path validation: a
    caller cannot reach outside `input_prefix` through it, and a leading-substring
    search is not a prefix search.

    A malformed token raises `ValueError`, not `Exception`, following #1304: the
    dispatcher picks the HTTP status from the exception's class name, so a bare
    `Exception` would answer 500 for what is plainly a bad request. The gate added
    with #1304 cannot catch this direction — it matches not-found wording only, and
    says so — which is why it is stated here.

    Only the rows for the requested page are held, while every match is counted,
    so memory is proportional to `limit` and the count is still the set's.
    """
    needle = search.lower()
    offset = 0
    if next_token:
        if not next_token.startswith(_SEARCH_OFFSET_PREFIX):
            raise ValueError("Invalid pagination token for a search")
        try:
            offset = max(0, int(next_token[len(_SEARCH_OFFSET_PREFIX) :]))
        except ValueError as exc:
            raise ValueError("Invalid pagination token for a search") from exc
    end = offset + limit

    documents = []
    match_count = 0
    scanned = 0
    truncated = False
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(
        Bucket=bucket,
        Prefix=input_prefix,
        PaginationConfig={"PageSize": _SEARCH_SCAN_PAGE_SIZE},
    ):
        for obj in page.get("Contents", []):
            scanned += 1
            key = obj["Key"]
            if key.endswith("/"):
                continue  # skip folder placeholder objects
            relative_name = key[len(input_prefix) :]
            if needle not in relative_name.lower():
                continue
            if offset <= match_count < end:
                documents.append(_document_row(obj, relative_name))
            match_count += 1
        if scanned >= _SEARCH_SCAN_KEY_BUDGET:
            # Truncated only if S3 says keys remain. Reaching the budget on the
            # last page means the scan finished, and reporting that as truncated
            # would caption an exact count as a lower bound and ask the user to
            # narrow a search that already saw the whole set.
            truncated = bool(page.get("IsTruncated"))
            break

    # Only matches this scan actually reached are offered as a next page. Offset
    # paging re-scans from the start and stops at the same budget, so a token past
    # what was scanned would return the same rows forever; a truncated search says
    # so instead, and the caller's remedy is a narrower search.
    return (
        documents,
        f"{_SEARCH_OFFSET_PREFIX}{end}" if match_count > end else None,
        match_count,
        truncated,
    )


def _attach_label_metadata(test_set_bucket, documents, deadline=None):
    """Add label source, alert counts, confidence and classes to a page of documents.

    Returns how many leading documents were read before ``deadline``; see
    ``attach_label_metadata``.
    """
    return attach_label_metadata(s3_client, test_set_bucket, documents, deadline)


def _is_valid_test_set_structure(s3_client, bucket, prefix):
    """Check if prefix contains an input/ folder (baseline/ optional).

    Also checks for a .uploading marker file which indicates the CLI is still
    uploading files. This prevents a race condition where the resolver auto-detects
    and validates a test set before all files (especially baselines) are uploaded.
    See: https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/193

    baseline/ is not required: a documents-only set is a legitimate unlabeled set
    awaiting generateDraftLabels, and requiring it would hide such sets from
    discovery. The .uploading marker, not the presence of baselines, is what guards
    against reading a half-done upload. A partially-labeled set is still reported as
    FAILED by _validate_test_set_files.
    """
    try:
        # Check for upload-in-progress marker
        try:
            s3_client.head_object(Bucket=bucket, Key=f"{prefix}/.uploading")
            logger.info(
                f"Skipping {prefix} - upload in progress (.uploading marker found)"
            )
            return False
        except Exception:
            pass  # No marker = not uploading, proceed with validation

        # Check for input/ folder
        input_response = s3_client.list_objects_v2(
            Bucket=bucket, Prefix=f"{prefix}/input/", MaxKeys=1
        )

        return input_response.get("KeyCount", 0) > 0

    except Exception as e:
        logger.error(f"Error checking test set structure for {prefix}: {str(e)}")
        return False


# Bound on how many labelState probes one listTestSets call performs. The list path
# is otherwise pure DynamoDB and is the most frequently hit query in Test Studio.
# Probed sets record the result, so the sets skipped here are genuinely picked up by
# the next call rather than the cap re-rolling over an arbitrary subset.
MAX_LABEL_STATE_PROBES = 25

# And a wall-clock bound, because the count cap does not limit latency: each probe
# paginates a set's input/ and baseline/ prefixes, so 25 probes over 500-document sets is
# far more time than belongs on the query TestSets.tsx polls every 3 seconds. Same idiom
# as HARVEST_TIME_BUDGET_SECONDS. Sets not reached are picked up by the next call, which
# is true rather than aspirational because each probe records its result.
#
# Checked between probes, not inside one, so this bounds how many probes are *started*
# rather than capping total duration: a single enormous set can overrun it by however
# long its own pagination takes. The function timeout is the real backstop there. Worth
# knowing before treating 5 seconds as a latency guarantee.
LABEL_STATE_PROBE_BUDGET_SECONDS = 5

# Statuses in which a set's S3 contents are still being written, so coverage read from
# S3 is not evidence about the set's real label state. Used to skip reconciliation
# rather than act on a half-copied prefix, and by deleteTestSets to refuse a set a job
# is still writing. Every member needs a window in STALE_STATUS_HOURS: a status nothing
# can age out would make a set whose job died undeletable. (A row with no
# statusUpdatedAt cannot be aged either; deleteTestSets lets those through.)
IN_FLUX_TEST_SET_STATUSES = frozenset({"UPDATING", "COPYING", "GENERATING", "QUEUED"})


# How long a test set may sit in a non-terminal status before the host gives up on it.
# Per status, because the plausible durations differ by orders of magnitude: a synthetic
# generation legitimately runs for hours (its own runtime ceiling is ~8h), whereas a file
# copy does not. Generous on purpose — declaring a live run dead is worse than a spinner
# that lasts a little longer than it should. COPYING is one file-copier invocation,
# whose function timeout is 15 minutes.
STALE_STATUS_HOURS = {"GENERATING": 12, "UPDATING": 2, "QUEUED": 2, "COPYING": 2}


def _reap_abandoned_test_sets(items):
    """Fail test sets whose non-terminal status has no owner left to clear it.

    GENERATING is written by the synthetic-generator extension and cleared by its
    runtime. If that runtime dies mid-run — or the extension is uninstalled — nothing
    remaining can clear it, and Test Studio renders the status as an in-progress
    spinner, so the set shows "Generating…" indefinitely, across reloads and redeploys,
    because the state is a database record rather than client state. Observed on a dev
    stack: a set stuck for over an hour, then permanently once the extension was
    removed. The same applies to UPDATING if the file copier dies.

    Deliberately lives in the host resolver rather than the extension: the whole point
    is to survive the extension being absent.

    A set with no ``statusUpdatedAt`` is left alone unless its status is QUEUED, where
    ``createdAt`` marks the same moment. Records written before that field existed
    cannot be aged, and presuming them dead would fail live work.
    """
    now = datetime.now(timezone.utc)
    for item in items:
        status = item.get("status")
        max_hours = STALE_STATUS_HOURS.get(status)
        if max_hours is None:
            continue
        stamp = item.get("statusUpdatedAt") or (
            item.get("createdAt") if status == "QUEUED" else None
        )
        since = _parse_utc_timestamp(stamp)
        if since is None:
            continue
        idle_hours = (now - since).total_seconds() / 3600
        if idle_hours < max_hours:
            continue

        test_set_id = item.get("id") or item.get("PK", "").replace("testset#", "")
        error = (
            f"{status} for {int(idle_hours)}h with no progress; the job that owns this "
            "status is gone. The documents already written are unaffected."
        )
        try:
            # boto3 directly rather than db_client: this needs a ConditionExpression,
            # so that a job which reported in between the read and this write wins.
            boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"]).update_item(
                Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
                UpdateExpression="SET #st = :failed, #er = :e",
                ConditionExpression="#st = :seen",
                ExpressionAttributeNames={"#st": "status", "#er": "error"},
                ExpressionAttributeValues={
                    ":failed": "FAILED",
                    ":seen": status,
                    ":e": error,
                },
            )
            # Only after the write lands. Mutating first would report FAILED to the
            # caller in exactly the case the condition exists to catch — a job that
            # reported COMPLETED between the read and the write.
            item["status"] = "FAILED"
            item["error"] = error
            logger.warning(f"Reaped abandoned test set {test_set_id}: {error}")
        except Exception as e:  # noqa: BLE001 — reaping must not fail the list
            logger.info(f"Did not reap test set {test_set_id}: {e}")


def _reconcile_label_state(items):
    """Repair ``labelState`` on sets that gained ground truth after registration.

    labelState is derived once, when a set is first registered, and afterwards only
    moved by draft-label harvest and reset. Nothing re-derives it when *already
    labelled* documents are added to an existing set — which is exactly what the
    synthetic generator does, writing documents and their baselines straight to S3.
    A set can therefore hold 47 documents of ground truth and still report
    "Unlabeled" with no estimated accuracy, which understates it where the number
    matters most.

    It corrects in both directions. A set can also become *less* labelled than its
    record claims — add documents without baselines to a labelled set and "labeled" is
    simply wrong — and a state that only ever ratchets upward would keep asserting
    ground truth that is no longer complete. (A set promoted in error by an earlier,
    laxer version of this function self-heals for the same reason.)

    Overstating is worse than understating, so the decision is deliberately strict:

    * **Sets owned by a labeling job are never touched.** The harvest writes
      ``draft-machine`` labels under the same ``baseline/`` prefix and only sets
      labelState once it reaches COMPLETED, so a running — or failed — harvest is a
      set with baseline objects that are *not* ground truth. Flipping those to
      "labeled" would put a green badge on unreviewed machine output, start the
      effort estimator on it, and suppress the "Labeling failed" warning.
    * **Coverage must be complete.** Decided by ``_validate_test_set_files``, the
      same helper registration uses, so repair and registration cannot disagree
      about what "labeled" means. One labelled document out of 47 is not a labelled
      set.
    * **Drafts are recorded as drafts.** If the baselines are machine drafts the
      state becomes "draft", never "labeled".

    Converging, too: the fileCount a probe ran against is recorded, so a set is probed
    once per membership change rather than on every read — which is also what makes
    re-checking already-labelled sets affordable, since membership rarely changes.
    Known limitation: baselines added for documents that were *already* in the set (a
    hand-upload straight to S3, rather than a generation that adds documents) leave
    fileCount unchanged and are not re-probed until it changes.
    """
    # An optional repair must never be the reason a list fails. A deployment without
    # the bucket configured simply does not get reconciliation.
    bucket = os.environ.get("TEST_SET_BUCKET")
    if not bucket:
        return
    probes = 0
    deadline = time.monotonic() + LABEL_STATE_PROBE_BUDGET_SECONDS
    for item in items:
        if probes >= MAX_LABEL_STATE_PROBES or time.monotonic() > deadline:
            logger.info(
                "labelState reconciliation stopped after %d probe(s); the rest are "
                "picked up by the next list",
                probes,
            )
            break
        # A labeling job owns this set's labelState; see the docstring.
        if item.get("labelJobId") or item.get("labelJobStatus"):
            continue
        # A set whose contents are still being written is not evidence of anything. The
        # copier lands input/ keys before the matching baseline/ folders, so probing
        # mid-copy sees real-but-temporary incomplete coverage and demotes a labelled
        # set. It self-heals — fileCount changes at COMPLETED, which invalidates the
        # marker and forces a re-probe — but the user watching the list sees the badge
        # flip and flip back, and the probes spent to get there are wasted.
        # Nor is one being deleted: its folder is emptying, and the unconditional
        # labelState write below could recreate a stub row after the delete.
        if item.get("status") in IN_FLUX_TEST_SET_STATUSES or (
            item.get("status") == DELETING_TEST_SET_STATUS
        ):
            continue
        test_set_id = item.get("id") or item.get("PK", "").replace("testset#", "")
        if not test_set_id:
            continue
        # -1 stands for "no file count recorded", so a set without one still converges
        # instead of being re-probed on every list and consuming the budget forever. A
        # real count appearing later differs from -1, which re-probes as it should.
        file_count = _as_int(item.get("fileCount"))
        probe_key = file_count if file_count is not None else -1
        # Keyed on membership rather than on the current state, so the same probe
        # promotes an under-stated set and demotes an over-stated one. A set whose
        # membership has not changed since it was last validated costs nothing.
        if _as_int(item.get("labelProbedFileCount")) == probe_key:
            continue

        probes += 1
        try:
            validation = _validate_test_set_files(
                s3_client, bucket, test_set_id, allow_unlabeled=True
            )
        except Exception as e:  # noqa: BLE001 — probing must not fail the list call
            logger.warning(f"Could not probe labels for {test_set_id}: {e}")
            continue

        # A transient S3 failure inside the validator surfaces as a sentinel
        # dict (validation_failed=True) whose ``labeled=False`` value would
        # otherwise persistently demote a labelled row to 'unlabeled' AND
        # cache that demotion via `_remember_label_probe`, making it sticky
        # until the fileCount changes. Skip this row on this pass; the next
        # getTestSets after S3 recovers will re-probe.
        if validation.get("validation_failed"):
            logger.warning(
                f"Skipping labelState reconciliation for {test_set_id}: "
                f"validator failed transiently ({validation.get('error')})."
            )
            continue

        if validation.get("labeled"):
            state = (
                "draft" if _probed_labels_are_drafts(bucket, test_set_id) else "labeled"
            )
            reason = "every document carries a baseline"
        else:
            # Coverage is incomplete, so "labeled" is an overstatement whatever the
            # record says. Reached by adding documents without baselines to a labelled
            # set, and by a set promoted in error before this check was strict.
            state = "unlabeled"
            reason = "not every document carries a baseline"

        current = item.get("labelState")
        _remember_label_probe(test_set_id, probe_key)
        if current == state:
            continue

        item["labelState"] = state
        try:
            db_client.update_item(
                key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
                update_expression="SET labelState = :ls",
                expression_attribute_values={":ls": state},
            )
            logger.info(
                f"Corrected labelState for {test_set_id}: '{current}' -> '{state}' "
                f"({reason})"
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Could not persist labelState for {test_set_id}: {e}")


def _probed_labels_are_drafts(bucket, test_set_id):
    """True when this set's baselines are machine drafts rather than ground truth.

    Reads one section result. The harvest writes drafts for a whole run at once, so a
    single key is representative; being wrong here can only mis-label a mixed set as
    "draft", which understates rather than overstates.
    """
    try:
        page = s3_client.list_objects_v2(
            Bucket=bucket, Prefix=f"{test_set_id}/baseline/", MaxKeys=10
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not list baselines for {test_set_id}: {e}")
        return False
    for obj in page.get("Contents") or []:
        if obj["Key"].endswith("/result.json"):
            return _existing_label_is_draft(bucket, obj["Key"])
    return False


def _remember_label_probe(test_set_id, file_count):
    """Record that a set was probed and had no complete ground truth.

    Without this the probe never converges: a genuinely unlabelled set writes no
    marker, so every listTestSets re-probes it forever. Callers pass -1 for a set with
    no recorded file count, so that case converges too.
    """
    if file_count is None:
        return
    try:
        db_client.update_item(
            key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            update_expression="SET labelProbedFileCount = :n",
            expression_attribute_values={":n": file_count},
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not record label probe for {test_set_id}: {e}")


def _validate_test_set_files(s3_client, bucket, prefix, allow_unlabeled=False):
    """Validate that input and baseline files match.

    Each input file must have a corresponding baseline folder with the exact same name
    (including extension). For example, input file 'doc.png' requires baseline folder 'doc.png/'.
    Any file extension is supported, and mixed extensions within a test set are allowed.

    ``allow_unlabeled=True`` permits a set with no baseline files at all, which is
    valid but unlabeled and awaits generateDraftLabels. A partially labeled set is an
    error either way, since it indicates a botched upload rather than a deliberate
    label-later flow.

    Also returns a ``signature`` string summarizing the current on-disk state
    (input/baseline counts + max LastModified). Callers use it as a cheap
    change-detector: identical signature => nothing to reconcile.
    """
    try:
        input_files = set()
        baseline_files = set()
        latest_modified = None

        def _observe(obj):
            # Track the max LastModified across every input+baseline object so a
            # single deleted file still moves the signature (count changes) and a
            # single overwritten baseline moves it too (LastModified changes).
            nonlocal latest_modified
            lm = obj.get("LastModified")
            if lm is not None and (latest_modified is None or lm > latest_modified):
                latest_modified = lm

        # Get input files
        paginator = s3_client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/input/"):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if not key.endswith("/"):  # Skip directories
                    filename = key.split("/")[-1]
                    input_files.add(filename)
                    _observe(obj)

        # Get baseline folder names (first folder after /baseline/)
        for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/baseline/"):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                if not key.endswith("/"):  # Skip directories
                    _observe(obj)
                    # Extract folder name after /baseline/
                    parts = key.split(f"{prefix}/baseline/", 1)
                    if len(parts) == 2 and "/" in parts[1]:
                        # First path component is the baseline folder name
                        folder_name = parts[1].split("/")[0]
                        if folder_name:
                            baseline_files.add(folder_name)

        signature = "{}:{}:{}".format(
            len(input_files),
            len(baseline_files),
            latest_modified.isoformat() if latest_modified is not None else "",
        )

        # Validate matching
        if len(input_files) == 0:
            return {
                "valid": False,
                "error": "No input files found",
                "input_count": 0,
                # Lets reconcile tell an emptied set (no labels left either) from
                # a set whose inputs vanished while its baselines survived.
                "baseline_count": len(baseline_files),
                "signature": signature,
            }

        if len(baseline_files) == 0:
            if allow_unlabeled:
                return {
                    "valid": True,
                    "input_count": len(input_files),
                    "labeled": False,
                    "signature": signature,
                }
            return {
                "valid": False,
                "error": "No baseline files found",
                "input_count": len(input_files),
                "signature": signature,
            }

        missing_baselines = input_files - baseline_files
        if missing_baselines:
            return {
                "valid": False,
                "error": f"Missing baseline files for: {', '.join(list(missing_baselines)[:3])}{'...' if len(missing_baselines) > 3 else ''}",
                "input_count": len(input_files),
                "signature": signature,
            }

        extra_baselines = baseline_files - input_files
        if extra_baselines:
            return {
                "valid": False,
                "error": f"Extra baseline files: {', '.join(list(extra_baselines)[:3])}{'...' if len(extra_baselines) > 3 else ''}",
                "input_count": len(input_files),
                "signature": signature,
            }

        return {
            "valid": True,
            "input_count": len(input_files),
            "labeled": True,
            "signature": signature,
        }

    except Exception as e:
        logger.error(f"Error validating test set files for {prefix}: {str(e)}")
        # ``validation_failed=True`` is the sentinel that says "the return
        # values below are not observations of the folder — they're placeholders
        # from a transient failure." Reconcile MUST check this before writing:
        # otherwise a throttled S3 call would return ``input_count=0``,
        # ``valid=False`` and no ``labeled`` key, and reconcile would happily
        # write that over a valid COMPLETED/labeled/N-file row, destroying its
        # state until the next successful call.
        error_text = caller_safe_error_summary(e)
        return {
            "valid": False,
            "validation_failed": True,
            "error": f"Validation error: {error_text}",
            "input_count": 0,
            "labeled": False,
            "signature": "",
        }


def _get_test_set_creation_time(s3_client, bucket, prefix):
    """Get the earliest creation time from files in the test set"""
    earliest_time = None

    # Check input folder for earliest file
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(
        Bucket=bucket, Prefix=f"{prefix}/input/", MaxKeys=10
    ):
        for obj in page.get("Contents", []):
            if not obj["Key"].endswith("/"):  # Skip directories
                if earliest_time is None or obj["LastModified"] < earliest_time:
                    earliest_time = obj["LastModified"]

    if earliest_time is None:
        raise Exception(f"No files found in {prefix}/input/ to determine creation time")

    return earliest_time.isoformat()


def _get_test_set_source(s3_client, bucket, prefix):
    """One HeadObject on ``<prefix>/.source`` producing the row's ``source`` value.

    Returns ``'synthetic'`` if the marker is present, ``'uploaded'`` if it is
    definitively absent (S3 404), or ``None`` if the answer is transiently
    unknown (throttling / 5xx / non-ClientError). Callers must treat ``None``
    as "don't overwrite the row's current source" — flipping synthetic → uploaded
    on a bad AWS day would misclassify silently.

    This is the *only* helper that reads the marker. Reconcile also uses its
    return value to build the ``contentSignature`` so a late marker write
    invalidates the fast path; feeding the signature from a second HeadObject
    would race this one and let ``signature=src=uploaded`` coexist with
    ``source='synthetic'`` in the same reconcile pass.
    """
    try:
        s3_client.head_object(Bucket=bucket, Key=f"{prefix}/.source")
        return "synthetic"
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        # S3 answers 404 as 404, but HeadObject with s3v4 sometimes surfaces
        # missing objects as NoSuchKey; treat both as definitively absent.
        if code in ("404", "NoSuchKey", "NotFound"):
            return "uploaded"
        if code in ("AccessDenied", "403", "Forbidden"):
            # Persistent IAM misconfiguration — not transient. Reconcile will
            # bail for this prefix (None return) until the IAM policy is
            # fixed, but log at ERROR so operators actually see the problem
            # instead of watching reconcile silently stop working. Returning
            # a fabricated 'uploaded' would silently rebrand every stack-
            # managed dataset on this stack; None is safer.
            logger.error(
                f"HeadObject for {prefix}/.source denied ({code}) — IAM policy "
                "on the resolver's role is missing s3:GetObject on the test-set "
                "bucket. Reconcile will bail for this prefix until fixed."
            )
            return None
        logger.warning(
            f"HeadObject for {prefix}/.source failed transiently ({code}); "
            "returning None (source unchanged)."
        )
        return None
    except Exception as e:
        # Anything that isn't a ClientError is definitely not "the object is
        # missing" — SDK/config bug, network unreachable, etc. Same treatment.
        logger.warning(
            f"Unexpected error checking {prefix}/.source: {e}; "
            "returning None (source unchanged)."
        )
        return None


def _compute_content_signature(base_signature, source):
    """Combine the validator's base signature with the source marker's state.

    Kept as one helper so the new-folder-discovery ``_create_test_set_tracking_entry``
    and the reconcile path write signatures in the *exact same format*.
    Divergence here forces every newly-discovered folder into one wasted full
    reconcile on the next poll to normalise the signature.

    ``source`` must be one of ``'synthetic' | 'uploaded'``. Callers must not
    pass ``None`` — they should bail before reaching this helper, because a
    signature containing the literal string ``|src=None`` would poison the
    stored signature and trigger a full-scan retry every subsequent poll.
    """
    return f"{base_signature}|src={source}"


def _create_test_set_tracking_entry(
    test_set_id,
    name,
    file_count,
    status,
    error=None,
    created_at=None,
    source=None,
    label_state=None,
    content_signature=None,
):
    """Create tracking table entry for direct upload test set.

    Returns False only when another writer created the row first; any other
    failure is logged and returns True, so the folder is still listed this poll.
    """
    try:
        now = datetime.utcnow().isoformat() + "Z"
        item = {
            "PK": f"testset#{test_set_id}",
            "SK": "metadata",
            "ItemType": "testset",
            "InitialEventTime": now,
            "id": test_set_id,
            "name": name,
            "description": "",  # Direct uploads don't have descriptions
            "filePattern": "",
            "fileCount": file_count,
            "status": status,
            "createdAt": now,
        }

        if source:
            item["source"] = source
        if label_state:
            item["labelState"] = label_state
        if error:
            item["error"] = error
        if content_signature:
            item["contentSignature"] = content_signature

        # Conditional: discovery registers a folder that had no row when the scan
        # read the table, and a create that lands in between must keep its row
        # rather than have it replaced by this discovery-shaped one.
        db_client.put_item(item, condition_expression="attribute_not_exists(PK)")
        logger.info(f"Created tracking entry for direct upload test set {test_set_id}")

    except Exception as e:
        if getattr(e, "error_code", None) == "ConditionalCheckFailedException":
            logger.info(
                f"Not registering {test_set_id}: a row was created for it during "
                "this scan"
            )
            return False
        logger.error(f"Error creating tracking entry for {test_set_id}: {str(e)}")
    return True


# Rows in one of these non-terminal states are being actively mutated by a
# copier/extractor/generator — reconcile MUST NOT touch them. Row-level
# protection here; ``ConditionExpression`` on the UpdateItem closes the race
# window between the read and the write. Gate 1 uses ``IN_FLUX_TEST_SET_STATUSES``
# (defined above), keyed as an explicit skip-list rather than an allow-list so
# legacy rows without a persisted ``status`` field remain reconcilable rather
# than permanently invisible.

# Minimum wait between full reconcile passes for the same prefix. Without this,
# the UI's 3 s fast poll (armed whenever any row on the page is non-terminal,
# ``TestSets.tsx``) repeats two paginated ``list_objects_v2`` calls plus a
# HeadObject per registered test set on every tick — for a 2000+ doc set the
# ``baseline/`` prefix alone is three or more LIST pages.
_RECONCILE_TTL_SECONDS = 30

# Per-request cap on reconcile probes, mirroring the label-state probe
# budget (MAX_LABEL_STATE_PROBES / LABEL_STATE_PROBE_BUDGET_SECONDS above).
# Reconcile does the same 2 x list_objects_v2 + 1 x HeadObject per prefix
# on a cold container; the resolver's Timeout is 60 s and MemorySize 1024 MB.
# Beyond this budget, the remainder of the prefixes are picked up by the
# next getTestSets call (which finds them in the warm-container memo when
# it comes back for them).
MAX_RECONCILE_PROBES = 25
RECONCILE_PROBE_BUDGET_SECONDS = 5

# Warm-container memo of the last time each prefix went through a full reconcile
# pass. Keyed by (region-agnostic) prefix → (last_signature, monotonic_time).
# Deliberately in-process rather than on the DDB row: keying on ``updatedAt``
# would require an unconditional DDB write to bump the timestamp even on the
# no-op path, defeating the whole point of the fast path. The memo resets on
# cold start — a fresh Lambda container simply pays for one full scan per set
# on its first invocation, which is bounded and fine.
_RECONCILE_MEMO: dict[str, tuple[str, float]] = {}


def _within_reconcile_ttl(prefix, existing_signature):
    """True when the warm-container memo says this prefix was scanned recently
    AND the DDB row's stored signature still matches what we cached — i.e.
    nobody else wrote to the row since our last pass, so we can skip the
    listing.
    """
    entry = _RECONCILE_MEMO.get(prefix)
    if entry is None:
        return False
    last_sig, last_ts = entry
    if (time.monotonic() - last_ts) >= _RECONCILE_TTL_SECONDS:
        return False
    # Another writer (copier/extractor/an out-of-process reconcile) may have
    # bumped the row; if the DDB signature drifted from what we cached, our
    # stability assumption no longer holds and we must re-check.
    return last_sig == existing_signature


# The row's ``source`` field carries dataset provenance that is not owned by
# the ``.source`` marker: HuggingFace-backed benchmark deployers (``fake-w2``,
# ``ocr-benchmark``, ``fcc``, ``docsplit``) and the ConfBench extension write
# strings like ``huggingface:amazon-agi/fake-w2``. Reconcile must only accept
# the marker's answer when the current value is one of these three
# "marker-owned" states — otherwise a first pass on a stack-managed benchmark
# would silently overwrite ``source`` with ``uploaded``, blank out the Source
# column in the UI and lose the provenance until the deployer re-runs on the
# next stack update.
_MARKER_OWNED_SOURCES = (None, "uploaded", "synthetic")


# Lazy singleton so we don't pay ``boto3.resource("dynamodb")`` construction
# cost per reconciled row inside a hot poll.
_tracking_table = None


def _get_tracking_table():
    global _tracking_table
    if _tracking_table is None:
        _tracking_table = boto3.resource("dynamodb").Table(os.environ["TRACKING_TABLE"])
    return _tracking_table


def _reconcile_test_set_tracking_entry(s3_client, bucket, prefix, existing_row):
    """Reconcile an already-registered test set against its current S3 contents.

    Direct S3 edits (files added or removed under ``<prefix>/input/`` or
    ``<prefix>/baseline/``) don't fire any event; without this helper the
    ``getTestSets`` short-circuit at ``if prefix in existing_test_sets: continue``
    leaves ``fileCount`` and ``status`` stale forever.

    **Not** literally the same treatment as new-folder discovery. New folders
    hard-fail on partial ``input`` ↔ ``baseline`` pairing because that
    indicates a broken upload. For a row that has already entered the
    labeling lifecycle, partial pairing is a legitimate state — the
    draft-labeling harvester writes baselines one document per poll (leaving
    a partial state mid-run), and ``clear_draft_labels`` deliberately keeps
    human-reviewed labels while removing machine drafts (leaving partial
    pairing as *steady* state). Applying the new-folder rule to those cases
    would flag every draft-labeling run as FAILED and demote the surviving
    reviewed labels to ``labelState=unlabeled``. Reconcile therefore
    refreshes ``fileCount`` and the signature on those rows but leaves
    ``status`` / ``labelState`` / ``error`` alone.

    Returns a dict of the reconciled fields merged with the existing row, so
    callers can propagate into the GraphQL response without a second DDB
    read. Returns None when the row is untouched.
    """
    try:
        # Gate 1 — row-status. Copiers/extractors write fileCount+status
        # eagerly under UPDATING/QUEUED; reconciling on top would race them.
        # Skip-list (not allow-list) so legacy rows without a ``status`` are
        # reconcilable rather than permanently invisible.
        if existing_row.get("status") in IN_FLUX_TEST_SET_STATUSES:
            return None

        # Gate 2 — labeling-job-status. The draft-labeling harvester leaves
        # the row's ``status`` at COMPLETED for the *entire* run while it
        # writes baselines document-by-document. Partial pairing is the
        # transient invariant of that flow — reconcile flagging it as FAILED
        # would break every draft-labeling job that reached the resolver
        # mid-run (i.e. all of them, since ``getTestSets`` polls every 3s).
        if existing_row.get("labelJobStatus") == "RUNNING":
            return None

        # Gate 3 — warm-container TTL. The signature match short-circuits the
        # DDB write but not the two paginated ``list_objects_v2`` calls that
        # compute the signature. Under the UI's 3 s fast poll on a stack with
        # N test sets that is 2N list_objects_v2 requests every 3 s per Lambda
        # container. The memo says "this prefix was fully scanned within the
        # last _RECONCILE_TTL_SECONDS and DDB still shows the signature we
        # cached" — cold starts pay the scan cost once, then coast.
        if _within_reconcile_ttl(prefix, existing_row.get("contentSignature")):
            return None

        validation = _validate_test_set_files(
            s3_client, bucket, prefix, allow_unlabeled=True
        )

        # A transient S3 failure in the validator returns a sentinel dict
        # (``validation_failed=True``) whose fields would otherwise look like
        # "the folder is now empty and broken" — writing that over a real row
        # destroys its state. Bail without a DDB write; the next successful
        # reconcile will handle it.
        if validation.get("validation_failed"):
            logger.warning(
                f"Skipping reconcile for {prefix}: validation failed transiently "
                f"({validation.get('error')})"
            )
            return None

        # One HeadObject on ``.source`` produces the row's source value AND
        # the signature's src component — using two separate HeadObjects that
        # could disagree on a marker landing between them would let
        # ``|src=uploaded`` coexist with ``source='synthetic'`` and force a
        # spurious full reconcile on the next poll.
        detected_source = _get_test_set_source(s3_client, bucket, prefix)

        # If the marker check failed transiently we cannot build a coherent
        # signature (writing ``|src=None`` would poison the stored value and
        # trigger a full-scan retry every subsequent poll until the next
        # write happens to succeed). Bail — the next reconcile after the TTL
        # expires will retry.
        if detected_source is None:
            logger.warning(
                f"Skipping reconcile for {prefix}: source marker check failed "
                "transiently — cannot build a coherent signature."
            )
            return None

        base_signature = validation.get("signature", "")
        new_signature = _compute_content_signature(base_signature, detected_source)
        old_signature = existing_row.get("contentSignature")

        # Fast path: signature unchanged AND we already have one on the row =>
        # no S3 delta since last reconcile. Rows written before this change lack
        # contentSignature entirely — reconcile them once so they get a
        # baseline. Also update the memo so subsequent polls within the TTL
        # window can skip the S3 listing entirely.
        if old_signature and old_signature == new_signature:
            _RECONCILE_MEMO[prefix] = (new_signature, time.monotonic())
            return None

        new_file_count = validation.get("input_count", 0)
        existing_label_state = existing_row.get("labelState")
        existing_source = existing_row.get("source")

        # Reconcile only ever sees rows that were previously registered, and
        # partial input/baseline pairing is NEVER the "botched upload" signal
        # on an already-registered row. That signal belongs to first-discovery
        # (_create_test_set_tracking_entry) — by the time we get here, the
        # folder has passed that check once. Partial pairing here is one of:
        #  - draft-labeling harvest mid-run (per-poll baselines)
        #  - clear_draft_labels leaving human labels + drop drafts (steady)
        #  - direct-S3 add of an input on a labelled set (before its baseline)
        #  - stack-managed dataset with per-doc processing failures
        # None of these are FAILED conditions.
        #
        # We deliberately do NOT key this decision on labelState, because
        # _reconcile_label_state (index.py:2595, ships from develop) runs
        # earlier in the same get_test_sets call and CAN demote labelState
        # to 'unlabeled' in-place on the item we receive. A softening keyed
        # on labelState=='labeled' would then be defeated by that demoter
        # — the exact interaction that produced the round-4 blocker.
        # Keying on the validator's error class survives the demoter
        # because it looks at S3, not at the row.
        error_message = validation.get("error") or ""
        partial_pairing = not validation["valid"] and (
            error_message.startswith("Missing baseline files for:")
            or error_message.startswith("Extra baseline files:")
        )
        # The one remaining hard-fail: every input file has been deleted from
        # S3 but the row survives. Truly broken; user should see it.
        no_inputs = not validation["valid"] and error_message == "No input files found"

        if partial_pairing:
            # Refresh fileCount and signature; leave status / labelState alone.
            # Recovery direction (FAILED → COMPLETED when the pairing is fully
            # restored) is handled by the valid-branch below.
            new_status = existing_row.get("status")
            new_label_state = existing_label_state
            # Error message must reflect the CURRENT partial-pairing state, not
            # the one recorded at first-discovery time. Example: a row that
            # started FAILED with "Missing baseline files for: a.pdf, b.pdf,
            # c.pdf", then the user added baselines for a.pdf and b.pdf. The
            # validator now reports "Missing baseline files for: c.pdf". If we
            # kept the old error, the UI would show all three names still.
            # Only meaningful when the row is FAILED; a COMPLETED row shouldn't
            # carry an error field.
            if new_status == "FAILED":
                new_error = validation.get("error")
            else:
                new_error = existing_row.get("error")
        elif (
            no_inputs
            and existing_row.get("status") == "FAILED"
            and not _has_keep_marker(s3_client, bucket, prefix)
        ):
            # A FAILED row whose prefix never received documents is a refused
            # upload (the extractor rejected the zip; only the archive remains),
            # not an emptied set: create-empty and Remove both write the .keep
            # marker and COMPLETED themselves. Keep the status and the recorded
            # reason so the table's "FAILED — why?" stays true past the first
            # refresh.
            new_status = "FAILED"
            new_error = existing_row.get("error") or error_message
            new_label_state = existing_label_state
        elif no_inputs:
            # A set with no documents is a legitimate state, not a broken one: a
            # set can be created empty, and removing its last document leaves it
            # empty. Any earlier error is cleared. labelState is 'unlabeled' when
            # no baselines remain either (the Remove path deletes both). When the
            # inputs vanished but draft baselines survived — a hand edit in S3 —
            # 'draft' is preserved: writing 'unlabeled' here would let a later
            # restore promote unreviewed machine drafts to 'labeled', and
            # _reconcile_label_state cannot undo that on a row that carries a
            # labelJobId.
            new_status = "COMPLETED"
            new_error = None
            baselines_remain = int(validation.get("baseline_count") or 0) > 0
            new_label_state = (
                "draft"
                if existing_label_state == "draft" and baselines_remain
                else "unlabeled"
            )
        elif validation["valid"]:
            # Fully paired OR unlabeled-with-no-baselines (allow_unlabeled=True
            # path). Both are healthy states.
            new_status = "COMPLETED"
            new_error = None
            # labelState transitions: 'unlabeled', 'draft' (machine labels
            # awaiting review), 'labeled' (uploaded or reviewed). The
            # validator only sees folder shape; a fully-paired folder could
            # be either 'draft' or 'labeled'. Preserve 'draft' when it was
            # already there — writing 'labeled' would silently promote
            # unreviewed drafts to "verified" ground truth, which is exactly
            # what the draft-labeling workflow exists to prevent.
            if validation.get("labeled"):
                if existing_label_state == "draft":
                    new_label_state = "draft"
                else:
                    new_label_state = "labeled"
            else:
                new_label_state = "unlabeled"
        else:
            # Fallback: validator reported valid=False but the error class
            # was neither Missing/Extra baseline nor "No input files found".
            # Present-day validator only emits those three, so this branch is
            # unreachable today — it exists so a future validator error class
            # doesn't silently mark a broken set as COMPLETED (as the previous
            # unconditional else did). Hard-fail with the current error string
            # and preserve labelState so a subsequent classification recovery
            # keeps whatever lifecycle state the row was in.
            new_status = "FAILED"
            new_error = error_message or "Validation failed (unknown error class)"
            new_label_state = existing_label_state

        # Determine which fields actually changed so we don't issue a DDB write
        # (or a DDB stream event) for a no-op.
        changed = {}
        if existing_row.get("fileCount") != new_file_count:
            changed["fileCount"] = new_file_count
        if existing_row.get("status") != new_status:
            changed["status"] = new_status
        if existing_row.get("labelState") != new_label_state:
            changed["labelState"] = new_label_state
        # Only adopt the marker's answer for marker-owned sources. HuggingFace
        # or ConfBench provenance is authoritative — the ``.source`` marker's
        # absence is not evidence that a stack-managed dataset should be
        # rebranded 'uploaded'. The signature still folds in detected_source
        # unchanged; that converges after one write regardless.
        if (
            existing_source in _MARKER_OWNED_SOURCES
            and existing_source != detected_source
        ):
            changed["source"] = detected_source
        # Error handling is asymmetric: SET when we have one, REMOVE when we
        # don't. Use ``in`` rather than truthiness so an empty-string error
        # attribute would also trigger REMOVE.
        clear_error = "error" in existing_row and not new_error
        if new_error and existing_row.get("error") != new_error:
            changed["error"] = new_error
        if existing_row.get("contentSignature") != new_signature:
            changed["contentSignature"] = new_signature

        if not changed and not clear_error:
            # Nothing to persist, but we did do the full scan — memoize so the
            # next poll inside the TTL takes the fast path.
            _RECONCILE_MEMO[prefix] = (new_signature, time.monotonic())
            return None

        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        changed["updatedAt"] = now

        # Build one UpdateItem with SET for changed fields and (optionally)
        # REMOVE for the error attribute when the set is clean again. The
        # ConditionExpression has two clauses:
        #  1. Status must still be in {COMPLETED, FAILED} — this closes the
        #     race with TestSetFileCopier / TestSetZipExtractor / the synthetic
        #     generator writing a non-terminal status in the window between our
        #     read and this write.
        #  2. contentSignature must still match what we read (or still be
        #     missing if it was missing) — this closes the race between two
        #     concurrent reconciles: A and B both read sig X, B computes a
        #     fresh sig Y and writes, A finishes its listing later with a
        #     stale view and would otherwise clobber Y with a stale sig. With
        #     the signature match, A's write is rejected and A returns None;
        #     A's memo divergence check will trip on the next poll and re-scan.
        expr_names = {"#st": "status", "#sig": "contentSignature"}
        old_sig = existing_row.get("contentSignature")
        expr_values = {
            ":completed": "COMPLETED",
            ":failed": "FAILED",
            # Empty string is a sentinel that no real signature can take
            # (the format is ``count:count:iso|src=...``, always non-empty).
            # When old_sig is missing the OR branch attribute_not_exists wins;
            # when old_sig has a value, that branch matches; when someone else
            # moved the row, both fail and the condition rejects.
            ":old_sig": old_sig if old_sig else "",
        }
        set_parts = []
        for i, (field, value) in enumerate(changed.items()):
            name_key = f"#f{i}"
            value_key = f":v{i}"
            expr_names[name_key] = field
            expr_values[value_key] = value
            set_parts.append(f"{name_key} = {value_key}")

        update_expression = "SET " + ", ".join(set_parts)
        if clear_error:
            # Only include #err in ExpressionAttributeNames when it appears in
            # the expression — DynamoDB errors on unused attribute names.
            expr_names["#err"] = "error"
            update_expression += " REMOVE #err"

        # Write is allowed when the row is not being actively mutated
        # (terminal status OR no status attribute at all — legacy rows) AND
        # the signature we read is still current (or missing).
        condition_expression = (
            "(attribute_not_exists(#st) OR #st IN (:completed, :failed)) "
            "AND (attribute_not_exists(#sig) OR #sig = :old_sig)"
        )

        # This write goes to the table directly rather than through
        # DynamoDBClient. `DynamoDBClient.update_item` accepts a
        # `condition_expression` and surfaces the rejection as a DynamoDBError with
        # error_code "ConditionalCheckFailedException", which is the only part of
        # the error this handler reads — so either route expresses the race guards
        # below. Prefer the wrapper in new code.
        try:
            _get_tracking_table().update_item(
                Key={"PK": f"testset#{prefix}", "SK": "metadata"},
                UpdateExpression=update_expression,
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ConditionExpression=condition_expression,
            )
        except ClientError as e:
            if (
                e.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                logger.info(
                    f"Skipping reconcile for {prefix}: row was moved by "
                    "another writer between our read and this write "
                    "(status changed to non-terminal, OR another reconcile "
                    "wrote a fresher contentSignature). Our memo-divergence "
                    "check will pick up the newer state on the next poll."
                )
                return None
            raise
        # Success — record what we just wrote so the memo can short-circuit
        # subsequent polls inside the TTL window.
        _RECONCILE_MEMO[prefix] = (new_signature, time.monotonic())
        logger.info(
            f"Reconciled test set {prefix}: {sorted(changed.keys())}"
            + (" (+cleared error)" if clear_error else "")
        )

        # Merge into the in-memory row so the caller can return fresh values
        # without a second DDB read.
        merged = dict(existing_row)
        merged.update(changed)
        if clear_error:
            merged.pop("error", None)
        return merged

    except Exception as e:
        # Reconcile is best-effort; a transient S3/DDB failure must not break
        # the whole getTestSets response. The next call will retry.
        # ``logger.exception`` captures the traceback so a programmer bug
        # (KeyError, AttributeError, TypeError) is visible in CloudWatch
        # instead of being indistinguishable from a fast-path skip.
        logger.exception(f"Error reconciling test set {prefix}: {str(e)}")
        return None


def list_bucket_files(args):
    logger.info(
        f"Listing files with pattern: {args['filePattern']} from bucket type: {args['bucketType']}"
    )

    file_pattern = args["filePattern"]
    # A 400 for a value the operation does not know, not the 500 a bare Exception
    # was answered with.
    bucket_type = require_choice(
        "bucketType", args["bucketType"], TEST_SET_SOURCE_BUCKET_TYPES
    )
    modified_after = args.get("modifiedAfter")

    # Determine which bucket to use based on bucket type
    if bucket_type == "input":
        bucket = os.environ["INPUT_BUCKET"]
    else:
        bucket = os.environ["TEST_SET_BUCKET"]

    files = find_matching_files(bucket, file_pattern, modified_after=modified_after)
    logger.info(f"Found {len(files)} matching files in {bucket_type} bucket")

    return files


def validate_test_file_name(args):
    logger.info(f"Validating test file name: {args['fileName']}")

    test_set_name = args["fileName"]
    test_set_id = f"{test_set_name.replace(' ', '-').lower()}"

    # A failed lookup raises rather than answering "does not exist": the wizard
    # reports an error as one, and a false "free" would send it on to a create.
    item = db_client.get_item({"PK": f"testset#{test_set_id}", "SK": "metadata"})

    if item:
        logger.info(f"Test set {test_set_id} already exists")
        return {"exists": True, "testSetId": test_set_id}
    logger.info(f"Test set {test_set_id} does not exist")
    return {"exists": False, "testSetId": None}
