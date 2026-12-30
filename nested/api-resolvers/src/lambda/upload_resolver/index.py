# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# src/lambda/upload_resolver/index.py

import json
import logging
import os

import boto3
from botocore.config import Config

from idp_common import s3_targets, testrun_documents
from idp_common.api_adapter import caller_error_text
from idp_common.cognito_groups import groups_from_claim
from idp_common.config.attribute_mappings import AttributeMappingStore
from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.config.prefix_mappings import (
    PrefixMappingStore,
    canonical_key,
    resolve_config_assignment,
)
from idp_common.config.tenants import (
    TenantStore,
    ingest_rejection_reason,
    is_strict_isolation,
)
from idp_common.config_scope import (
    STRICT_UNSCOPED_DENY,
    ScopeLookupError,
    caller_email_from_claims,
    caller_sub_from_claims,
    resolve_allowed_config_versions,
    scope_allows,
)
from idp_common.document_attributes import (
    SIDECAR_SHA256_METADATA_KEY,
    SIDECAR_URI_METADATA_KEY,
    encode_for_upload,
    sidecar_key_for,
    sidecar_sha256,
    validate_attributes,
)
from idp_common.document_scope import (
    CONFIG_VERSION_ATTRIBUTES,
    DOCUMENT_PK_PREFIX,
    DOCUMENT_SK,
    TEST_RUN_BASELINE_REFUSAL,
    config_version_of_item,
    is_absent,
    tracked_config_version,
)
from idp_common.document_versions import output_namespace_in_use
from idp_common.review_queues.section_writes import (
    PAGE_TEXT,
    artifact_shape,
    assert_not_in_review,
)
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)
# Get LOG_LEVEL from environment variable with INFO as default

# Two S3 clients: one for the presigned URLs handed to the browser, one for this
# resolver's own S3 API calls. See the long note in test_set_resolver/index.py —
# same reasoning, same failure mode. S3_ENDPOINT_URL is the S3 interface VPC
# endpoint host; presigning with it is correct (offline signing, the URL is for
# the browser), but calling S3 with it from this NON-VPC-attached function hangs
# on private addresses it cannot route to, which the 29s REST API Gateway
# integration ceiling turns into an unexplained 504.
#
# Data-plane calls here are listSampleDocuments / uploadSampleDocument
# (get_object on the manifest, list_objects_v2, copy_object).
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
# S3 configuration to get wrong (see the fuller note in test_set_resolver). A
# public deployment has no endpoint or route to misconfigure and keeps botocore's
# stock timeouts, so this change cannot introduce a new way for it to fail.
# 2 total attempts, worst case 2 x (3s connect + 8s read) = 22s, inside the 29s
# API Gateway integration budget.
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
s3_config = Config(
    signature_version="s3v4",
    s3={"addressing_style": "path"},
    **_S3_DATAPLANE_BOUNDS,
)
s3_client = boto3.client("s3", config=s3_config)

# Which bucket and key an upload may target. `bucket` and `prefix` are request
# arguments and this function's role holds write on every bucket the deployment uses,
# so the request is bounded here or not at all. One allow-list shared byte-for-byte
# with the read path in get_file_contents_resolver and the write path in
# discovery_upload_resolver — see s3_targets, and test_s3_targets_vendored.py, which
# fails if a copy diverges.
ALLOWED_BUCKETS = s3_targets.resolve_allowed_buckets()

# The buckets `uploadDocument` writes, by the environment variable naming each. The
# allow-list above is every bucket this deployment owns; this is the subset the
# operation is for: a new document in the Input bucket, an edited page text of an
# existing document in the Output bucket, and an object of an existing document in
# the Evaluation Baseline bucket (see _assert_document_artifact_target). The
# Configuration bucket (its `config_library/` and `samples/` key spaces ship with a
# deployment) and the Test Set bucket (written by the test-set operations) are not
# destinations of this operation, and neither is any other bucket.
UPLOAD_DOCUMENT_DESTINATIONS = (
    "INPUT_BUCKET",
    "OUTPUT_BUCKET",
    "EVALUATION_BASELINE_BUCKET",
)

# Of those, the buckets whose objects belong to an existing document: a write there
# must land under a tracked document's own key, and that document must be inside the
# caller's configuration scope.
DOCUMENT_ARTIFACT_DESTINATIONS = ("OUTPUT_BUCKET", "EVALUATION_BASELINE_BUCKET")

# The deepest owner walk one upload may make. A document key plus its artifact path
# is far shallower than this; a key deeper than it is refused rather than walked.
_MAX_OWNER_CANDIDATES = 32

_ARTIFACT_REFUSAL = "Unauthorized: you are not permitted to write that object."


def _caller_in_groups(event, allowed):
    """Defense-in-depth RBAC check against the caller's Cognito groups.

    The schema restricts this field via @aws_cognito_user_pools(cognito_groups),
    but we also enforce the group server-side so the operation is never reachable
    by an unauthorized caller even if the schema directive is missing or
    misconfigured (e.g. the prior @aws_auth directive, which AppSync silently
    ignores on a multi-auth API).
    """
    groups = groups_from_claim(
        (event.get("identity") or {}).get("claims", {}).get("cognito:groups")
    )
    return bool(set(allowed).intersection(groups))


_dynamodb = boto3.resource("dynamodb")
_cloudwatch = boto3.client("cloudwatch")
# The tracking table: the owner of a document-artifact upload, its scope and review
# state, and the placement checks on a new document. Optional: without it every
# document-artifact upload is refused (see _assert_document_artifact_target).
TRACKING_TABLE = os.environ.get("TRACKING_TABLE")
_tracking_table = _dynamodb.Table(TRACKING_TABLE) if TRACKING_TABLE else None
METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "IDP")

# What a document-artifact upload reads from each candidate owner's tracking row: its
# profile (the scope check), its Test Studio markers (a run document's baseline is its
# test set's) and its review state (a queued document is edited through its item).
_OWNER_ROW_ATTRIBUTES = (
    "PK",
    *CONFIG_VERSION_ATTRIBUTES,
    *testrun_documents.MARKER_ATTRIBUTES,
    "HITLStatus",
)


def _owner_row(candidate):
    """The tracking row of ``candidate``, projected, or None when it has none."""
    return _tracking_table.get_item(
        Key={"PK": f"{DOCUMENT_PK_PREFIX}{candidate}", "SK": DOCUMENT_SK},
        ProjectionExpression=", ".join(_OWNER_ROW_ATTRIBUTES),
    ).get("Item")


def _assert_document_artifact_target(event, bucket_name, object_key):
    """Refuse an Output- or Evaluation-Baseline-bucket write the operation does not serve.

    Objects in those buckets live under the key of the document they belong to
    (``<ObjectKey>/pages/<n>/...``, ``<ObjectKey>/sections/<id>/...``), and
    ``ObjectKey`` may itself contain ``/``. The owner is therefore the longest
    **proper** ancestor of the key that the tracking table has a document row for;
    the key itself is never its own owner, because an object at a document's own key
    in these buckets is not an artifact of it. No owner refuses, for every caller: a
    write that belongs to no document has no purpose this operation serves. An
    owner outside the caller's configuration scope refuses too, with the same
    message, so the refusal does not say which documents exist.

    Below an in-scope owner:

    * **Output bucket**: only a page's text (``section_writes.PAGE_TEXT``), which is
      what the Edit Page Text dialog saves. Every other object there (section
      results, review drafts and status, recorded usage, summaries, run objects) is
      refused with the same message; section results are written through
      ``saveDocumentSectionEdits``. A document in a review queue is refused its page
      text too (``QUEUE_MANAGED``, a 400), after the scope check so that answer is
      given only for a document the caller may write.
    * **Evaluation Baseline bucket**: refused for a Test Studio run's document, for
      every group, with the refusal ``copyToBaseline`` gives; that document's ground
      truth is its test set's.

    Fails closed on an unwired tracking table. A read failure propagates as a 5xx,
    which mints nothing.
    """
    destinations = s3_targets.resolve_allowed_buckets(
        names=DOCUMENT_ARTIFACT_DESTINATIONS
    )
    if bucket_name not in destinations:
        return
    if _tracking_table is None:
        logger.warning(
            "Rejecting a document-artifact upload: TRACKING_TABLE is not configured"
        )
        raise PermissionError(_ARTIFACT_REFUSAL)

    segments = object_key.split("/")
    candidates = ["/".join(segments[:n]) for n in range(len(segments) - 1, 0, -1)]
    if not candidates:
        logger.warning(
            "Rejecting a document-artifact upload: the key names no document"
        )
        raise s3_targets.ResourceAccessDenied(_ARTIFACT_REFUSAL)
    if len(candidates) > _MAX_OWNER_CANDIDATES:
        logger.warning(
            "Rejecting a document-artifact upload: the key has more than %d segments",
            _MAX_OWNER_CANDIDATES,
        )
        raise s3_targets.ResourceAccessDenied(_ARTIFACT_REFUSAL)

    owner = owner_row = None
    for candidate in candidates:
        owner_row = _owner_row(candidate)
        if owner_row:
            owner = candidate
            break
    if owner is None:
        logger.warning(
            "Rejecting a document-artifact upload: no tracked document owns the key"
        )
        raise s3_targets.ResourceAccessDenied(_ARTIFACT_REFUSAL)

    scope = _allowed_config_versions(event)
    if scope is not None and not scope_allows(scope, config_version_of_item(owner_row)):
        logger.warning(
            "Rejecting a document-artifact upload: the owning document's "
            "configuration profile is outside the caller's scope"
        )
        raise s3_targets.ResourceAccessDenied(_ARTIFACT_REFUSAL)

    if bucket_name == os.environ.get("OUTPUT_BUCKET"):
        if artifact_shape(owner, object_key) != PAGE_TEXT:
            logger.warning(
                "Rejecting a document-artifact upload: the key is not a page's "
                "text of the owning document"
            )
            raise s3_targets.ResourceAccessDenied(_ARTIFACT_REFUSAL)
        # Raises ValueError (QUEUE_MANAGED) -> 400.
        assert_not_in_review(owner_row)
        return

    if testrun_documents.is_test_run_document(
        owner, owner_row, testrun_documents.RunRecordLookup(_tracking_table)
    ):
        logger.warning(
            "Rejecting an Evaluation Baseline upload: the owning document is a "
            "Test Studio run's"
        )
        # The same refusal, word for word, that copyToBaseline gives.
        raise ValueError(TEST_RUN_BASELINE_REFUSAL)


_PLACEMENT_REFUSAL = "Unauthorized: that location is reserved and cannot be written to."


def _assert_new_document_placement(object_key):
    """Refuse an Input-bucket upload whose key belongs to something else already.

    Two cases, each a key whose meaning another record already fixes:

    * **Under a test run's folder.** A Test Studio run's documents are
      ``<test_run_id>/<file>``, copied there by the run itself. A document an upload
      put there would be read as one of the run's, and replacing one of the run's
      own inputs would reprocess it under the finished run. So no upload may target
      a key whose first folder names a run with a ``testrun#<id>`` record, existing
      document or not.
    * **Inside another document's outputs.** A new document's outputs go to
      ``<key>/...`` in the Output bucket; when that path already holds objects (for
      example ``<parent>/sections`` while the parent's section results are there),
      the two documents would share one namespace and nothing downstream can tell
      their objects apart (see ``output_namespace_in_use``). A re-upload of an
      existing document is unaffected: its key has a tracking row, and the objects
      there are its own.

    Fails closed: with no tracking table, a key with a folder is refused, because
    whether it is under a run cannot be answered.
    """
    if testrun_documents.candidate_run_id(object_key) is not None:
        if _tracking_table is None:
            logger.warning(
                "Rejecting an upload into a folder: TRACKING_TABLE is not configured, "
                "so whether the folder is a test run's cannot be checked"
            )
            raise s3_targets.ResourceAccessDenied(_PLACEMENT_REFUSAL)
        if testrun_documents.is_test_run_document(
            object_key, None, testrun_documents.RunRecordLookup(_tracking_table)
        ):
            logger.warning("Rejecting an upload into a test run's folder")
            raise s3_targets.ResourceAccessDenied(_PLACEMENT_REFUSAL)

    if _tracking_table is not None and not is_absent(
        tracked_config_version(_tracking_table, object_key)
    ):
        return
    output_bucket = os.environ.get("OUTPUT_BUCKET")
    if not output_bucket:
        logger.warning(
            "Rejecting an upload: OUTPUT_BUCKET is not configured, so whether the "
            "key is inside another document's outputs cannot be checked"
        )
        raise s3_targets.ResourceAccessDenied(_PLACEMENT_REFUSAL)
    if output_namespace_in_use(s3_client, output_bucket, object_key):
        logger.warning(
            "Rejecting an upload whose key already holds another document's outputs"
        )
        raise s3_targets.ResourceAccessDenied(_PLACEMENT_REFUSAL)


def _emit(metric_name):
    """Fire-and-forget telemetry, into the ROOT stack's namespace.

    Dimensionless on purpose, which is the opposite of what ``queue_sender`` and
    ``reprocess_document_resolver`` do for ``PrefixMappingApplied``: those carry a
    ``Prefix`` dimension so the dashboard's ``SEARCH('{<ns>,Prefix} ...')``
    expression finds them. ``PrefixMappingLookupFailed`` is read by an **alarm** on
    the bare metric, and a dimensioned datum would not be in the alarm's
    time series -- so it has to be dimensionless to be seen at all. There is also
    nothing useful to dimension it by here: the read that failed was of the whole
    mapping set, not of anything about this key.
    """
    try:
        _cloudwatch.put_metric_data(
            Namespace=METRIC_NAMESPACE,
            MetricData=[{"MetricName": metric_name, "Value": 1, "Unit": "Count"}],
        )
    except Exception:  # noqa: BLE001
        pass  # telemetry must never affect an upload


# Per-container scope cache. The UI calls uploadDocument once per file, so a
# multi-file upload would otherwise cost one UsersTable query per file. Only
# successful lookups are cached; a failure is never remembered as an answer.
_user_scope_cache: dict = {}


def _prefix_mappings():
    """The deployment's config prefix mappings, or ``[]``.

    Fails open on a read error, deliberately, and the asymmetry with the scope check
    below is the point. A mapping that cannot be read means a destination is
    *unmapped* as far as this request is concerned, which is the state the
    deployment was in before the feature existed; a *scope* that cannot be read
    means the caller cannot be placed, and that denies (see
    ``_allowed_config_versions``). Refusing every upload because a routing table is
    unreadable would make a transient DynamoDB error an outage of the UI's primary
    action.

    ⚠️ **The fail-open is bounded, and the bound is what the metric is for.** The
    premise "unmapped as far as this request is concerned" holds only while the read
    also fails at ingest, and the mapping set is read **twice**, seconds apart, by
    two different roles. If this read fails and ``queue_sender``'s succeeds, the
    upload is scope-checked against an *unmapped* destination -- so it resolves to
    the caller's own metadata profile or the active one, both in scope -- and is then
    assigned the mapping's profile at ingest, which can land a scoped caller's
    document in a profile outside their own scope. That is the thing the new check
    exists to prevent, so the window is not left to an ERROR log: this is the third
    emitter of ``PrefixMappingLookupFailed`` and ``PrefixMappingLookupFailedAlarm``
    fires on the first occurrence. The availability trade stands; the invisibility
    did not.
    """
    table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
    if not table_name:
        # Logged and alarmed on the same footing as a read failure, because the
        # window it opens is identical and this one would otherwise be the only
        # branch that opens it with no signal at all. The variable is wired
        # unconditionally by the nested template, so reaching this means the
        # deployment is misconfigured -- which is exactly when an operator needs to
        # be told rather than left with uploads that are quietly unscoped against
        # whatever mapping governs the destination.
        logger.error(
            "CONFIGURATION_TABLE_NAME is not set, so this destination is treated "
            "as unmapped and cannot be scope-checked against any mapping"
        )
        _emit("PrefixMappingLookupFailed")
        return []
    try:
        return PrefixMappingStore(_dynamodb.Table(table_name)).list()
    except Exception as e:  # noqa: BLE001
        logger.error(
            "Could not read the configuration prefix mappings (%s); treating this "
            "destination as unmapped",
            e,
        )
        _emit("PrefixMappingLookupFailed")
        return []


def _attribute_mappings():
    """The configuration attribute mappings (#1851), or ``[]``.

    Fails open for the reason ``_prefix_mappings`` gives, with its own metric.
    """
    table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
    if not table_name:
        _emit("AttributeMappingLookupFailed")
        return []
    try:
        return AttributeMappingStore(_dynamodb.Table(table_name)).list()
    except Exception as e:  # noqa: BLE001
        logger.error(
            "Could not read the configuration attribute mappings (%s); treating "
            "this upload's attributes as unmapped",
            type(e).__name__,
        )
        _emit("AttributeMappingLookupFailed")
        return []


def _tenant_boundary_reason(object_key, profile):
    """Strict mode: why ingest would refuse this upload on tenant grounds, or ``None``.

    The same rule ``queue_sender`` applies a moment later
    (``idp_common.config.tenants.ingest_rejection_reason``), asked here so the
    caller gets a 400 instead of a presigned POST for a document that is going to
    be recorded FAILED. Fails closed, unlike ``_prefix_mappings``: ingest refuses
    to process when the tenant set cannot be read, so minting a URL here would only
    defer the same refusal. ``submission_source`` is ``None`` because a web
    upload can never carry one (the presigned POST does not list the field).

    Uncached on purpose, unlike the scope lookup beside it: the tenant index is one
    small consistent read, and caching it would let an upload be approved against a
    tenant set an Admin has just changed.
    """
    if not is_strict_isolation():
        return None
    table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
    if not table_name:
        raise RuntimeError(
            "CONFIGURATION_TABLE_NAME is not set, so the tenant boundary for this "
            "upload cannot be checked"
        )
    tenants = TenantStore(_dynamodb.Table(table_name)).list()
    return ingest_rejection_reason(object_key, profile, tenants)


def _allowed_config_versions(event):
    """The caller's configuration scope, or a refusal.

    Fail-closed: a scope that cannot be evaluated is not a caller without
    restrictions. ``resolve_allowed_config_versions`` raises ``ScopeLookupError`` for
    that case and this turns it into a ``PermissionError``, which the dispatcher maps
    to HTTP 403.
    """
    claims = (event.get("identity") or {}).get("claims", {}) or {}
    try:
        scope = resolve_allowed_config_versions(
            caller_email_from_claims(claims),
            users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
            dynamodb=_dynamodb,
            caller_sub=caller_sub_from_claims(claims),
            cache=_user_scope_cache,
        )
        # This resolver looks Admins up as well, and has always held an Admin who
        # carries a scope row to it. Strict isolation must not weaken that, so the
        # only thing an Admin is spared here is the deny-everything sentinel an
        # UNSCOPED caller resolves to under Strict, which would otherwise leave an
        # Admin with no scope row unable to upload at all. A scoped Admin stays
        # scoped in both modes, so Strict is never looser than Off.
        if scope == [STRICT_UNSCOPED_DENY] and _caller_in_groups(event, ("Admin",)):
            return None
        return scope
    except ScopeLookupError:
        logger.warning(
            "Denying an upload: the caller's configuration scope could not be evaluated"
        )
        raise PermissionError(
            "Unauthorized: your configuration scope could not be determined."
        )


def _profile_exists(manager, cache=None):
    """A callable answering "does this profile head item exist?", or ``None``.

    ``ProjectionExpression`` matters: a configuration body is tens to hundreds of KB
    gzipped into the same item.

    ``cache`` memoizes the answer for one request. A batch sample expands to many
    files and the whole loop runs inside API Gateway's 29s integration ceiling, so
    without it the cost is two DynamoDB round trips per file for answers that
    cannot change within the call.
    """
    memo = {} if cache is None else cache

    def exists(profile):
        if profile not in memo:
            item = manager.table.get_item(
                Key={"Configuration": f"Config#{profile}"},
                ProjectionExpression="Configuration",
            ).get("Item")
            memo[profile] = bool(item)
        return memo[profile]

    return exists


def _published_revision(manager, cache=None):
    """``resolve_published_revision``, memoized for one request. See above."""
    memo = {} if cache is None else cache

    def published(profile):
        if profile not in memo:
            memo[profile] = manager.resolve_published_revision(profile)
        return memo[profile]

    return published


def _configuration_manager():
    """A ConfigurationManager over this deployment's table.

    ⚠️ **Refuses rather than degrading when the table is not wired.** Returning
    ``None`` here would leave ``active_profile`` unanswerable, and an upload that
    names no profile then resolves to no profile — which the scope guard cannot
    compare, so a scoped caller is *not refused*. That is fail-OPEN on the
    commonest upload shape there is, and it would silently disable the check this
    resolver exists to apply.

    The same reasoning as ``_allowed_config_versions``, which raises on an
    unreadable users table: the resolver and the environment variables that
    configure it are one CloudFormation resource deployed together, so an unset
    one is a template fault, and reading a template fault as "no restrictions" is
    how the fault becomes the vulnerability. ``queue_sender`` is the deliberate
    opposite and fails open, because it handles an S3 event with no caller to
    scope — there is nothing there for a refusal to protect.
    """
    table_name = os.environ.get("CONFIGURATION_TABLE_NAME")
    if not table_name:
        logger.error(
            "CONFIGURATION_TABLE_NAME is not set; refusing uploads rather than "
            "resolving a destination whose configuration scope cannot be checked. "
            "This is a deployment fault — the template wires it unconditionally."
        )
        raise PermissionError(
            "Unauthorized: uploads are not configured for this deployment."
        )
    return ConfigurationManager(table_name=table_name)


def resolve_destination(
    event,
    object_key,
    version=None,
    revision=None,
    mappings=None,
    exists_cache=None,
    revision_cache=None,
    attributes=None,
):
    """What configuration an upload to ``object_key`` would process under.

    This is the control that closes a gap predating prefix mappings:
    ``uploadDocument`` checked the caller's Cognito *group* and the target *bucket*,
    but never their ``allowedConfigVersions``. The ``version`` argument was stamped
    into the presigned POST verbatim, so a scoped Author could already put a document
    into any Configuration Profile in the deployment — which is the
    document-visibility partition for every scoped user — simply by naming it.

    Prefix mappings add a second route to that same gap: with a mapping in place, the
    *destination prefix* chooses the profile, with no metadata involved at all. So
    the check has to be on the **resolved** profile rather than on the requested one.
    Checking the request would leave the prefix route wide open; checking the
    resolution covers both with one rule, and keeps covering any future route that
    goes through ``resolve_config_assignment``.

    Returns the ``ConfigAssignment``. Raises ``PermissionError`` (HTTP 403) when the
    resolved profile is outside the caller's scope, and ``ValueError`` (HTTP 400)
    when a prefix mapping in ``reject`` conflict mode would refuse the upload at
    ingest — refusing here is strictly better than minting a URL for an upload that
    is going to fail.

    ⚠️ **Every seam ``resolve_config_assignment`` accepts must be supplied here, and
    with the same meaning the ingest path gives it.** This function answers the same
    question ``queue_sender`` will answer about the same object a moment later, and
    the two answers diverge the instant the seam sets differ — the pure resolver is
    deterministic, so a disagreement can only come from the inputs:

    * Omitting ``published_revision`` makes an unpinned request's effective revision
      ``None``, which then "disagrees" with a mapping pinned to the revision that
      profile has in fact published. A ``reject`` mapping would refuse an upload
      here that ingest accepts — a 400 on a legitimate upload the preview said was
      fine.
    * Omitting ``active_profile`` leaves the resolved profile ``None`` whenever no
      mapping matches and no ``version`` was named, and a ``None`` profile skips the
      scope guard entirely. That is the most common upload shape there is, so the
      scope check this function exists for would not run on it — the gap would be
      *reported* closed while the widest route stayed open.
    * Omitting ``profile_exists`` lets a mapping naming a deleted profile resolve to
      a phantom, where ingest would fall through and flag it.

    ``scripts/tests/test_prefix_mapping_call_sites.py`` asserts this across all four
    callers, because the resolver's own suite cannot see a caller by construction.
    """
    allowed = _allowed_config_versions(event)
    manager = _configuration_manager()
    assignment = resolve_config_assignment(
        object_key,
        metadata_profile=version,
        metadata_revision=revision,
        mappings=_prefix_mappings() if mappings is None else mappings,
        active_profile=manager.resolve_active_version,
        published_revision=_published_revision(manager, revision_cache),
        profile_exists=_profile_exists(manager, exists_cache),
        # `allowed` is empty for an unscoped caller, which `scope_allows` reads as
        # unrestricted — so this adds no restriction to the common case.
        allowed_profiles=list(allowed) if allowed else None,
        # The caller's attributes and the attribute mappings (#1851): a profile an
        # attribute mapping would claim is scope-checked like a named one. Read
        # only when the upload carries attributes.
        attributes=attributes,
        attribute_mappings=_attribute_mappings() if attributes else [],
    )
    if assignment.scope_denied:
        logger.warning(
            "Denying an upload to %r: the resolved Configuration Profile is outside "
            "the caller's scope %s",
            object_key,
            sorted(allowed),
        )
        # Names neither the profile nor the scope -- a 403 reporting which profile
        # it refused is a profile-name enumeration oracle -- but it does say what
        # to do, because the commonest way to reach this is not an attack.
        #
        # ⚠️ A scoped caller uploading with NO profile selected lands here on a
        # stack where nothing has been activated: `resolve_active_version` answers
        # `default` in that case, and `default` is outside their scope. Refusing is
        # right (a document under a profile they cannot see is one they cannot find
        # again), and selecting a profile is the remedy -- so the message has to
        # carry it, since the detail that would explain it cannot be disclosed.
        raise PermissionError(
            "Unauthorized: this upload would use a Configuration Profile outside "
            "your allowed configuration scope -- either the one you selected, or "
            "the one that governs this destination. Select a Configuration Profile "
            "you have access to, or upload to a different folder."
        )
    if assignment.rejected:
        raise ValueError(assignment.reason)
    boundary = _tenant_boundary_reason(object_key, assignment.profile)
    if boundary:
        logger.warning("Rejecting an upload to %r: %s", object_key, boundary)
        raise ValueError(boundary)
    return assignment


def assert_named_configuration_exists(version, revision=None, exists_cache=None):
    """Refuse an upload that names a profile, or a revision of one, that does not exist.

    The name is stamped on the object as ``config-version`` and the document is
    processed under it, so a name that does not exist fails the document in the
    workflow, after it has replaced whatever the key held. ``reprocessDocument``
    refuses a profile that does not exist; this is that refusal for the upload
    routes. Called after ``resolve_destination``, so a scoped caller learns
    nothing here about a profile outside their scope, which that check has already
    refused. A revision is checked only where revision history is kept.
    """
    if not version:
        return
    manager = _configuration_manager()
    if not _profile_exists(manager, exists_cache)(version):
        raise ValueError(
            f"Configuration Profile {version!r} does not exist. Select an "
            "existing profile."
        )
    if revision is None:
        return
    try:
        number = int(revision)
    except (TypeError, ValueError):
        raise ValueError("revision must be a whole number") from None
    revisions = manager.revisions
    if revisions.enabled and revisions.get_entry(version, number) is None:
        raise ValueError(
            f"Revision {number} of Configuration Profile {version!r} does not "
            "exist. Select an existing revision."
        )


def assert_revision_may_run(event, version, revision):
    """Refuse a caller who is not an Admin a revision they may not choose to run.

    The revision stamped on the upload is the one the document runs, and choosing
    it is decided as restoring it is (``ConfigurationManager.revision_run_refusal``):
    a profile's published revision is open to anyone who may use the profile,
    another revision to an Author only for a profile they may write, and another
    revision of ``default`` or of a stack-managed profile to an Admin only. A
    revision is stamped only with a profile, so one without a profile is not
    checked. Called after ``assert_named_configuration_exists``.
    """
    if revision is None or not version or _caller_in_groups(event, ("Admin",)):
        return
    refusal = _configuration_manager().revision_run_refusal(version, revision)
    if refusal:
        raise PermissionError(refusal)


def assert_replaceable_document(event, object_key):
    """Refuse a new upload to the key of a tracked document the caller may not replace.

    An upload to an existing document's key replaces its file and processes it
    again, so it is held to what ``reprocessDocument`` holds a document to: the
    document's own profile must be inside the caller's scope, refused with the
    message an out-of-scope document artifact gets so the answer does not name
    the document's profile, and a document in a review queue is refused
    (``QUEUE_MANAGED``) for every role, since its reviewer's claim would be left
    on a run that no longer exists. A key with no tracking row is a new document
    and passes.

    Fails closed: with no tracking table, whether the key is a tracked document
    cannot be answered, so the upload is refused.
    """
    if _tracking_table is None:
        logger.warning(
            "Rejecting an upload to the Input bucket: TRACKING_TABLE is not "
            "configured, so whether the key is a tracked document cannot be checked"
        )
        raise s3_targets.ResourceAccessDenied(_ARTIFACT_REFUSAL)
    row = _owner_row(object_key)
    if not row:
        return
    scope = _allowed_config_versions(event)
    if scope is not None and not scope_allows(scope, config_version_of_item(row)):
        logger.warning(
            "Rejecting an upload over a tracked document whose configuration "
            "profile is outside the caller's scope"
        )
        raise s3_targets.ResourceAccessDenied(_ARTIFACT_REFUSAL)
    # Raises ValueError (QUEUE_MANAGED) -> 400.
    assert_not_in_review(row)


def _requested_attributes(raw):
    """The caller's document attributes, validated, or ``{}`` when none were sent.

    ``attributes`` is ``AWSJSON``: the UI sends a JSON-encoded string and the REST
    dispatcher also passes an already-parsed object through, so both are read. The
    rules are ``idp_common.document_attributes``'s, applied strictly: this route has
    a caller to answer, so an invalid set is refused (``ValueError`` -> HTTP 400)
    rather than trimmed. The message names keys and reasons, never values.

    ⚠️ The refusal is re-raised as a plain ``ValueError`` on purpose. The dispatcher
    sees only the ``errorType`` the Lambda runtime reports, which is the exception's
    class *name*, and maps exactly ``ValueError`` and ``KeyError`` to a 400; the
    subclass ``AttributeValidationError`` would reach the caller as an opaque 500.
    """
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise ValueError(
                "attributes must be a JSON object of key to value"
            ) from None
    try:
        return validate_attributes(raw)
    except ValueError as e:
        raise ValueError(str(e)) from None


def _attribute_metadata(bucket_name, object_key, attributes, base_metadata):
    """The user metadata to sign into the POST, carrying ``attributes``.

    The transport is chosen by ``encode_for_upload``, the rule the SDK uses: inline
    ``idp-attr-*`` names when the set reproduces exactly and the whole block, the
    configuration keys included, fits S3's 2 KB user-metadata limit; otherwise a
    sidecar. The sidecar is written here, with this function's role, at the one key
    intake accepts for this document (``sidecar_key_for``), *before* the URL is
    returned, so it exists by the time the browser's upload is processed. Only its
    URI and the SHA-256 of its body go into the POST, both signed like every other
    field; intake drops a sidecar whose bytes no longer match that hash.
    """
    metadata, sidecar_body = encode_for_upload(attributes, base_metadata)
    if sidecar_body is not None:
        sidecar_key = sidecar_key_for(object_key)
        s3_targets.assert_write_target_allowed(
            bucket_name, sidecar_key, ALLOWED_BUCKETS, logger=logger
        )
        s3_client.put_object(
            Bucket=bucket_name,
            Key=sidecar_key,
            Body=sidecar_body,
            ContentType="application/json",
        )
        metadata[SIDECAR_URI_METADATA_KEY] = f"s3://{bucket_name}/{sidecar_key}"
        # Binds the sidecar to this POST: intake uses it only if its bytes still
        # hash to this value, so a later mint for the same key cannot supply the
        # attributes of this upload.
        metadata[SIDECAR_SHA256_METADATA_KEY] = sidecar_sha256(sidecar_body)
        logger.info("Wrote the document attributes sidecar for %s", object_key)
    return metadata


def handler(event, context=None):
    """Dispatch upload-related resolver operations by GraphQL field name.

    Serves ``uploadDocument`` (presigned POST for local uploads),
    ``listSampleDocuments`` (read the bundled samples manifest), and
    ``uploadSampleDocument`` (server-side copy of a bundled sample into the
    InputBucket). ``uploadDocument`` remains the default when no field name is
    present so existing callers are unaffected.
    """
    # `attributes` is caller data (an account or claim number can be personal
    # data), so its values are never logged; the key itself stays visible.
    logger.info(
        "Received event: %s",
        json.dumps(sanitize_event_for_logging(event, extra_deny_keys=["attributes"])),
    )

    field_name = (event.get("info") or {}).get("fieldName") or "uploadDocument"

    if field_name == "listSampleDocuments":
        return _handle_list_sample_documents(event)
    if field_name == "uploadSampleDocument":
        return _handle_upload_sample_document(event)
    return _handle_upload_document(event)


def _handle_upload_document(event):
    """Generate a presigned POST URL for a local-file S3 upload."""
    try:
        # Defense-in-depth: uploadDocument is an Admin+Author operation.
        if not _caller_in_groups(event, ("Admin", "Author")):
            raise PermissionError(
                "Unauthorized: uploadDocument requires Admin or Author group"
            )

        # Extract variables from the event
        arguments = event.get("arguments", {})
        file_name = arguments.get("fileName")
        content_type = arguments.get("contentType", "application/octet-stream")
        prefix = arguments.get("prefix", "")
        version = arguments.get("version")  # Optional version parameter
        revision = arguments.get("revision")  # Optional revision of that version

        # The name is one key segment and the prefix a canonical relative path: the
        # key is built from both, and every check below is evaluated against it, so
        # a `/` in the name or a `..` in the prefix would choose a destination none
        # of them looked at. Same rule the read path and the test-set uploads use.
        s3_targets.assert_object_name(file_name)
        # A stored Content-Type is served back to browsers, so it must be one media
        # type. A near-miss such as `text/html,` is refused here rather than stored.
        if not content_type:
            content_type = "application/octet-stream"
        if s3_targets.media_type(content_type) is None:
            raise ValueError("contentType is not a valid media type")
        # What is stored is not necessarily what was asked for: a type a browser
        # renders as an active document (HTML, XML, SVG, script) is stored as
        # `application/octet-stream`, so the object cannot be served as one by any
        # path, including one that does not go through the read resolver's own
        # header overrides. The pipeline decides a document's type from its name
        # and content, never from this header.
        content_type = s3_targets.safe_content_type(content_type)

        # Optional caller-supplied document attributes (#1851). Validated before
        # anything else is decided, so an invalid set costs no lookups.
        attributes = _requested_attributes(arguments.get("attributes"))

        # Get bucket from arguments or fallback to INPUT_BUCKET if needed by patterns
        bucket_name = arguments.get("bucket")

        if not bucket_name and os.environ.get("INPUT_BUCKET"):
            # Support legacy pattern usage that relies on INPUT_BUCKET
            bucket_name = os.environ.get("INPUT_BUCKET")
            logger.info(f"Using INPUT_BUCKET fallback: {bucket_name}")
        elif not bucket_name:
            raise ValueError(
                "bucket parameter is required when INPUT_BUCKET is not configured"
            )

        # Sanitize file name to avoid URL encoding issues
        sanitized_file_name = file_name.replace(" ", "_")

        # Build the object key - only use prefix if provided, canonicalizing the
        # prefix so the key this POST is signed for is the same form everything
        # downstream reports.
        #
        # This is NOT what stops a non-canonical prefix evading a mapping:
        # `find_match` canonicalizes the object key itself, so `/finance/x.pdf`
        # resolves to the same mapping as `finance/x.pdf` whatever this site does,
        # and a `reject` mapping fires either way. What it buys is that the object
        # lands at the canonical key rather than at a near-duplicate differing only
        # in slashes — so the document's key, the `ConfigMappingPrefix` recorded
        # against it and what an operator sees in the bucket all agree, and a
        # re-upload of "the same" path cannot silently become a second object.
        prefix = canonical_key(prefix or "").rstrip("/")
        if prefix:
            object_key = f"{prefix}/{sanitized_file_name}"
        else:
            object_key = sanitized_file_name
        # After canonicalisation, which collapses empty and `.` segments but keeps
        # `..` (S3 keys have no parent directory). A `..` is refused instead of stored.
        s3_targets.assert_relative_key(object_key, what="prefix")

        # Constrain the target. `bucket` and `prefix` both come from the request, and
        # this function's role holds write on every bucket the deployment uses, so the
        # request is bounded here or not at all. Same allow-list the read path uses,
        # plus the write-once key rule, which only write paths consult.
        # Raises PermissionError -> HTTP 403.
        s3_targets.assert_write_target_allowed(
            bucket_name, object_key, ALLOWED_BUCKETS, logger=logger
        )

        # Which CONFIGURATION this destination implies, and whether this caller may
        # put a document into it. Covers the `version` argument and the destination
        # prefix with one check -- see resolve_destination. Only for the Input
        # bucket, because only a NEW document chooses a configuration profile. The
        # Output and Evaluation Baseline destinations hold objects of an existing
        # document, and are bounded instead by the owner check below
        # (`_assert_document_artifact_target`).
        #
        # ⚠️ The gate below is an equality against an environment variable, so an
        # UNSET `INPUT_BUCKET` makes it false and would SKIP the scope check rather
        # than apply it -- the opposite of what an unset `CONFIGURATION_TABLE_NAME`
        # does a few frames down, which refuses.
        #
        # So an unset variable refuses every upload through this resolver, and that
        # breadth is the decision rather than an accident. The Input bucket is
        # created by the parent stack and wired here unconditionally, so there is no
        # legitimate deployment of this function without it; an absent value means
        # the deployment is misconfigured, not that a document upload is not being
        # attempted. Narrowing the refusal to "only when the target IS the Input
        # bucket" cannot work, because with the variable unset there is nothing left
        # to recognise that bucket by -- which is the whole problem.
        #
        # It is deliberately not written as `and bucket_name not in ALLOWED_BUCKETS`.
        # `ALLOWED_BUCKETS` is derived from the same variables, so
        # `assert_write_target_allowed` above has already refused anything outside
        # it: that conjunct can never be true here, and a guard whose condition is
        # unreachable is precisely the silently-inoperative control this one exists
        # to avoid being.
        input_bucket = os.environ.get("INPUT_BUCKET")
        if not input_bucket:
            logger.error(
                "INPUT_BUCKET is not configured, so an upload cannot be "
                "scope-checked against the configuration it would process under"
            )
            raise PermissionError(
                "Unauthorized: this deployment is not configured to accept uploads."
            )

        # Attributes describe a document, and only Input-bucket objects are
        # documents; the other write targets are results and baselines. An argument
        # check, so it is answered before the destination and owner checks below,
        # whose answers depend on the bucket and the tracking table.
        if attributes and bucket_name != input_bucket:
            raise ValueError(
                "attributes can only be attached to a document uploaded to the "
                "input bucket"
            )

        # Which of the deployment's buckets this operation writes, and, in the two
        # whose objects belong to a document, that the key is one this operation
        # serves, under a tracked document inside the caller's scope.
        s3_targets.assert_destination_bucket(
            bucket_name, UPLOAD_DOCUMENT_DESTINATIONS, logger=logger
        )
        _assert_document_artifact_target(event, bucket_name, object_key)

        if bucket_name == input_bucket:
            # A new document may not land in a test run's folder or inside
            # another document's outputs (see _assert_new_document_placement).
            _assert_new_document_placement(object_key)
            resolve_destination(
                event, object_key, version, revision, attributes=attributes
            )
            assert_named_configuration_exists(version, revision)
            assert_revision_may_run(event, version, revision)
            assert_replaceable_document(event, object_key)
            # Note what this deliberately does NOT do: it does not rewrite `version`
            # to the resolved profile. The metadata keeps recording what was
            # REQUESTED, and queue_sender records what happened and why
            # (ConfigSource, ConfigMappingPrefix) on the tracking row. Rewriting it
            # here would make the two agree at ingest, so a mapping that overrode a
            # user's selection would stop being a conflict -- costing the
            # PrefixMappingConflict metric and the UI's conflict badge on exactly
            # the case an operator wants to see. The UI already warns before upload,
            # so nothing is a surprise to the person uploading.

        # Generate a presigned POST URL for uploading
        logger.info(
            f"Generating presigned POST data for: {object_key} with content type: {content_type}"
        )

        # Prepare fields and conditions
        fields = {"Content-Type": content_type}
        conditions = [
            ["content-length-range", 1, 104857600],  # 1 Byte to 100 MB
            {"Content-Type": content_type},
        ]

        # Add version as metadata
        base_metadata = {}
        if version:
            base_metadata["config-version"] = version
            # A revision only means something in the context of a profile, so it
            # is only stamped when one was chosen. The queue processor pins the
            # profile's current revision when this is absent.
            if revision is not None:
                base_metadata["config-revision"] = str(revision)
        # With no attributes this is `base_metadata` unchanged. Every name becomes
        # a field AND an exact-match condition, so S3 refuses a POST that alters
        # or adds any of them after signing.
        metadata = _attribute_metadata(
            bucket_name, object_key, attributes, base_metadata
        )
        for name, value in metadata.items():
            fields[f"x-amz-meta-{name}"] = value
            conditions.append({f"x-amz-meta-{name}": value})

        # Presign client: this URL goes to the browser, so it must carry the
        # VPC-endpoint host in private deployments.
        presigned_post = s3_presign_client.generate_presigned_post(
            Bucket=bucket_name,
            Key=object_key,
            Fields=fields,
            Conditions=conditions,
            ExpiresIn=900,  # 15 minutes
        )

        # The URL and key only. The full response carries the POST policy and its
        # signature, and anyone who can read this log group could replay an upload
        # to that key with them for as long as the 15-minute expiry lasts. Nothing
        # here needs the credential to be greppable, and the key is what a support
        # question is ever about.
        logger.info("Generated presigned POST data for %s", object_key)

        # Return the presigned POST data and object key.
        # usePostMethod is a STRING ("true") per the schema (PresignedUploadUrl.
        # usePostMethod: String!) and the UI parses it via
        # usePostMethod.toLowerCase() === 'true'. AppSync used to coerce a bool
        # to a string; the REST dispatcher passes JSON through verbatim, so a
        # bool here reaches the UI as `true` and breaks .toLowerCase(). Keep it
        # a string.
        return {
            "presignedUrl": json.dumps(presigned_post),
            "objectKey": object_key,
            "usePostMethod": "true",
        }

    except Exception as e:
        logger.error(f"Error generating presigned URL: {str(e)}")
        raise


# Samples manifest key within the ConfigurationBucket (mirrors the publish-time
# _SAMPLES_MANIFEST_FILE / SAMPLES_MANIFEST_KEY default).
_SAMPLES_MANIFEST_KEY = os.environ.get(
    "SAMPLES_MANIFEST_KEY", "config_library/samples-manifest.json"
)


def _load_samples_manifest():
    """Read and parse config_library/samples-manifest.json from the ConfigurationBucket."""
    config_bucket = os.environ.get("CONFIGURATION_BUCKET")
    if not config_bucket:
        raise ValueError("CONFIGURATION_BUCKET is not configured")
    obj = s3_client.get_object(Bucket=config_bucket, Key=_SAMPLES_MANIFEST_KEY)
    manifest = json.loads(obj["Body"].read())
    return config_bucket, manifest.get("samples", [])


def _handle_list_sample_documents(event):
    """Return the bundled sample documents from the manifest (Admin/Author/Viewer)."""
    try:
        if not _caller_in_groups(event, ("Admin", "Author", "Viewer")):
            raise PermissionError(
                "Unauthorized: listSampleDocuments requires Admin, Author, or Viewer group"
            )
        _, samples = _load_samples_manifest()
        return {"success": True, "samples": samples, "error": None}
    except PermissionError:
        raise
    except Exception as e:
        return {
            "success": False,
            "samples": None,
            "error": caller_error_text(e, operation="listSampleDocuments", event=event),
        }


def _handle_upload_sample_document(event):
    """Copy a bundled sample from the ConfigurationBucket into the InputBucket.

    For ``kind=document`` copies the single object; for ``kind=batch`` copies
    every document under the sample's prefix. Stamps the config version as
    object metadata (config-version) so downstream processing selects the right
    configuration, mirroring the presigned-POST x-amz-meta-config-version path.
    The InputBucket "Object Created" EventBridge rule then drives processing.
    """
    try:
        if not _caller_in_groups(event, ("Admin", "Author")):
            raise PermissionError(
                "Unauthorized: uploadSampleDocument requires Admin or Author group"
            )

        arguments = event.get("arguments", {})
        sample_id = arguments.get("sampleId")
        # Same canonicalization as uploadDocument, so the two paths really are
        # bounded alike rather than only commented as such: `canonical_key` does
        # more than strip slashes (it drops `.` segments and collapses repeats),
        # and a future change to it would otherwise silently split the two.
        prefix = canonical_key(arguments.get("prefix") or "").rstrip("/")
        version = arguments.get("version")
        revision = arguments.get("revision")
        if not sample_id:
            raise ValueError("sampleId is required")

        input_bucket = os.environ.get("INPUT_BUCKET")
        if not input_bucket:
            raise ValueError("INPUT_BUCKET is not configured")

        config_bucket, samples = _load_samples_manifest()
        sample = next((s for s in samples if s.get("id") == sample_id), None)
        if sample is None:
            raise ValueError(f"Unknown sampleId: {sample_id}")

        s3_key = sample.get("s3Key", "")
        kind = sample.get("kind", "document")

        # Resolve the source object keys within the ConfigurationBucket.
        if kind == "batch":
            source_prefix = s3_key.rstrip("/") + "/"
            paginator = s3_client.get_paginator("list_objects_v2")
            source_keys = [
                obj["Key"]
                for page in paginator.paginate(
                    Bucket=config_bucket, Prefix=source_prefix
                )
                for obj in page.get("Contents", [])
                if not obj["Key"].endswith("/")
            ]
        else:
            source_keys = [s3_key]

        if not source_keys:
            raise ValueError(f"No source files found for sample: {sample_id}")

        extra_args = {}
        if version:
            extra_args["Metadata"] = {"config-version": version}
            if revision is not None:
                extra_args["Metadata"]["config-revision"] = str(revision)
            extra_args["MetadataDirective"] = "REPLACE"

        # Read the mapping set ONCE, outside the loop. A batch sample expands to
        # many files and this path runs inside API Gateway's 29s integration
        # ceiling, so a strongly-consistent GetItem per file is latency this
        # operation did not previously spend. The scope lookup is already
        # per-container cached.
        mappings = _prefix_mappings()
        # Memoized across the loop for the same reason `mappings` is hoisted: the
        # answers cannot change within one request, and a batch sample pays per
        # file otherwise.
        exists_cache: dict = {}
        revision_cache: dict = {}

        # Every target is checked before any file is copied, so a refusal leaves
        # nothing of the sample behind.
        targets = []
        for source_key in source_keys:
            base_name = os.path.basename(source_key)
            target_key = f"{prefix}/{base_name}" if prefix else base_name
            # `prefix` is caller-supplied here too, so the copy destination is bounded
            # the same way as the presigned upload above -- including the
            # configuration-scope check on whatever profile the destination resolves
            # to. This path always writes to the Input bucket, so there is no
            # bucket condition to apply as there is on uploadDocument.
            s3_targets.assert_relative_key(target_key, what="prefix")
            s3_targets.assert_write_target_allowed(
                input_bucket, target_key, ALLOWED_BUCKETS, logger=logger
            )
            # The same placement rule as uploadDocument; this path performs the
            # write itself, so it is the only check between the request and S3.
            _assert_new_document_placement(target_key)
            resolve_destination(
                event,
                target_key,
                version,
                revision,
                mappings=mappings,
                exists_cache=exists_cache,
                revision_cache=revision_cache,
            )
            assert_named_configuration_exists(version, revision, exists_cache)
            assert_replaceable_document(event, target_key)
            targets.append((source_key, target_key))
        # Once for the request (it depends on the caller, the profile and the
        # revision only), after the per-file checks and before any file is copied.
        assert_revision_may_run(event, version, revision)

        object_keys = []
        for source_key, target_key in targets:
            s3_client.copy_object(
                CopySource={"Bucket": config_bucket, "Key": source_key},
                Bucket=input_bucket,
                Key=target_key,
                **extra_args,
            )
            object_keys.append(target_key)

        logger.info(
            f"Copied {len(object_keys)} sample file(s) for '{sample_id}' to "
            f"{input_bucket}"
        )
        return {"success": True, "objectKeys": object_keys, "error": None}
    except PermissionError:
        raise
    except Exception as e:
        return {
            "success": False,
            "objectKeys": None,
            "error": caller_error_text(
                e, operation="uploadSampleDocument", event=event
            ),
        }
