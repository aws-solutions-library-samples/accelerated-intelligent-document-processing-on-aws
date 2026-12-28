# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
DynamoDB-direct operations for the HTTP API dispatcher.

Under AppSync these fields were served by **VTL DynamoDB resolvers** (no Lambda).
The HTTP API has no VTL, so this module reimplements that exact behavior in
Python against the same tables. It is intentionally a faithful port of the VTL
in ``nested/api-resolvers/template.yaml`` (DiscoveryTableDataSource and
AgentTableDataSource resolvers).

Tables are passed via environment variables set by CloudFormation:
- ``TRACKING_TABLE_NAME``
- ``DISCOVERY_TABLE_NAME``
- ``AGENT_TABLE_NAME``
- ``USERS_TABLE_NAME`` (the caller's configuration scope, for the document reads)

Agent-job rows are user-scoped with ``PK = "agent#<userId>"`` / ``SK = jobId``
where ``userId`` is the caller's email (AppSync ``identity.username``) falling
back to ``sub`` then ``"anonymous"`` — matching the VTL exactly so a user only
sees their own jobs.
"""

import logging
import os
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from idp_common import document_scope, page_tokens, testrun_documents
from idp_common.api_adapter import ResourceAccessDenied
from idp_common.api_arguments import (
    PAGE_CURSOR_REFUSAL,
    encode_page_token,
    validate_start_key,
)
from idp_common.cognito_groups import groups_from_claim
from idp_common.config_scope import caller_sub_from_claims, scope_allows

logger = logging.getLogger(__name__)

_dynamodb = boto3.resource("dynamodb")

# Per-container cache of callers' configuration scopes, the shape and TTL every
# other consumer of ``config_scope`` uses. A scope change is an administrative act
# with that module's 60-second bound.
_user_scope_cache: Dict[str, Any] = {}

_VALID_DISCOVERY_STATUSES = {
    "PENDING",
    "IN_PROGRESS",
    "COMPLETED",
    "FAILED",
    "OPTIMIZATION_IN_PROGRESS",
    "OPTIMIZATION_COMPLETED",
    "OPTIMIZATION_FAILED",
    "QUEUED",
    "PREPARING",
    "EMBEDDING",
    "CLUSTERING",
    "ANALYZING",
}
_DISCOVERY_TERMINAL = {
    "COMPLETED",
    "FAILED",
    "OPTIMIZATION_COMPLETED",
    "OPTIMIZATION_FAILED",
}
_AGENT_TERMINAL = {"COMPLETED", "FAILED"}

# Optional discovery-status update fields -> attribute name (VTL parity).
_DISCOVERY_OPTIONAL_FIELDS = [
    "errorMessage",
    "discoveredClassName",
    "statusMessage",
    "multiInstanceHint",
    # Policy Discovery's structured warnings, a JSON string (AWSJSON).
    "warnings",
    "jobType",
    "currentStep",
    "totalDocuments",
    "clustersFound",
    "discoveredClasses",
    "reflectionReport",
]

_SHARDS_IN_DAY = 6
_SHARD_DIVIDER = 24 // _SHARDS_IN_DAY

_HANDLED = {
    # TrackingTable (DynamoDB-direct under AppSync)
    "getDocument",
    "listDocumentsDateHour",
    "listDocumentsDateShard",
    # DiscoveryTable
    "listDiscoveryJobs",
    "updateDiscoveryJobStatus",
    "deleteDiscoveryJob",
    # AgentTable
    "getAgentJobStatus",
    "listAgentJobs",
    "updateAgentJobStatus",
    "deleteAgentJob",
    # Circuit breaker — only handled here as the disabled-state fallback. When
    # the circuit breaker is ENABLED the field is routed to the dedicated
    # CircuitBreakerResolverFunction via FIELD_FUNCTION_MAP and never reaches
    # this module; when DISABLED that resolver Lambda doesn't exist (its ARN is
    # empty), so the dispatcher falls through to here for a graceful response.
    "getCircuitBreakerStatus",
}


def handles(field: str) -> bool:
    return field in _HANDLED


# Per-op RBAC, preserving the AppSync schema's authorization exactly. Under
# AppSync the @aws_cognito_user_pools(cognito_groups) directive gated these
# fields BEFORE the VTL resolver ran; the REST dispatcher's Cognito authorizer
# only authenticates, so the group check must be re-applied here (defense in
# depth, matching the Lambda-backed resolvers).
#   - value = set of allowed groups (caller must be in at least one)
#   - value = _ANY_GROUP      -> any caller holding at least one group; a caller
#                                in NO group is refused. Mirrors the expectations
#                                file's ANY_GROUP policy (see below).
#   - value = _ANY_AUTHENTICATED -> any authenticated user (schema type-default)
#   - value = _IAM_ONLY       -> backend/IAM principals only; NEVER a Cognito
#                                user. These are unreachable from the UI and the
#                                backend workers now write DynamoDB directly
#                                (APPSYNC_API_URL is empty), so reject outright.
#
# ``_ANY_AUTHENTICATED`` is a named object rather than the bare ``None`` it used
# to be because ``authz.REQUIRED_GROUPS``, consulted earlier in the same request,
# uses the absence of an entry to mean the OPPOSITE — deny. One value with two
# opposite meanings across two tables in one request path is a defect waiting to
# happen, so each table names its own sentinel and neither uses ``None``. (See
# ``authz._UNDECLARED``.)
#
# WHY ``_ANY_GROUP`` IS "AT LEAST ONE GROUP" AND NOT THE FIVE NAMES
# -----------------------------------------------------------------
# The policy in ``scripts/api_rbac_expectations.yaml`` is "at least one of the
# groups this stack creates", and the generator resolves that vocabulary out of
# ``template.yaml`` into ``api_rbac_manifest.json``. ``authz.enforce`` applies
# that exact list, and it runs EARLIER IN THE SAME REQUEST than anything here —
# ``dispatch`` is only reached from the handler, after the floor. So spelling the
# five names out again in this module would buy nothing and would go stale the
# day a sixth group is added to the template, which is the defect class this repo
# keeps hitting. Asserting only "the caller holds some group" keeps this layer
# free of a group-name list while still refusing the caller the tightening is
# about: the self-registered user whose ``cognito:groups`` claim is empty.
# ``test_ddb_direct_required_groups_agrees_with_the_manifest`` pins the
# relationship, requiring the manifest's policy for an ``_ANY_GROUP`` field to be
# the full vocabulary rather than some narrower list this check would not catch.
_IAM_ONLY = object()
_ANY_AUTHENTICATED = object()
_ANY_GROUP = object()
_REQUIRED_GROUPS: Dict[str, Any] = {
    # document content, and the means of obtaining it, requires an assigned group
    # (expectations: ANY_GROUP).
    "getDocument": _ANY_GROUP,
    # The two date-partition lists return raw TrackingTable index rows carrying
    # ObjectKey with no filtering, Test Studio runs' documents included, and the
    # rows carry nothing to filter those on. So they are for the groups that have
    # Test Studio (testrun_documents.TEST_STUDIO_GROUPS), as the expectations
    # file declares.
    "listDocumentsDateHour": set(testrun_documents.TEST_STUDIO_GROUPS),
    "listDocumentsDateShard": set(testrun_documents.TEST_STUDIO_GROUPS),
    "listDiscoveryJobs": {"Admin", "Author"},
    "deleteDiscoveryJob": {"Admin", "Author"},
    "updateDiscoveryJobStatus": _IAM_ONLY,
    "getAgentJobStatus": {"Admin", "Author", "Viewer"},
    "listAgentJobs": {"Admin", "Author", "Viewer"},
    "updateAgentJobStatus": _IAM_ONLY,
    # a mutation; further scoped to the caller's own PK inside the handler
    "deleteAgentJob": _ANY_GROUP,
    # `lastError` carries the pausing administrator's email after a manual pause
    "getCircuitBreakerStatus": _ANY_GROUP,
}


def _caller_groups(event: Dict[str, Any]) -> list:
    identity = event.get("identity") or {}
    claims = identity.get("claims") or {}
    groups = groups_from_claim(claims.get("cognito:groups"))
    return list(groups)


def _enforce_rbac(field: str, event: Dict[str, Any]) -> None:
    """Raise PermissionError if the caller isn't allowed to run `field`.
    Mirrors the AppSync schema directives (dispatcher maps PermissionError->403)."""
    # The default keeps the pre-existing behaviour for a field with no entry
    # (unreachable: dispatch() only serves _HANDLED, and a unit test asserts
    # _HANDLED == _REQUIRED_GROUPS.keys()). authz.enforce has already refused any
    # field that is undeclared THERE, which is the layer that default-denies.
    required = _REQUIRED_GROUPS.get(field, _ANY_AUTHENTICATED)
    if required is _ANY_AUTHENTICATED:
        return  # any authenticated user
    if required is _IAM_ONLY:
        logger.warning("Rejected IAM-only op %s from Cognito caller", field)
        raise PermissionError(f"Unauthorized: {field} is not callable via the API")
    if required is _ANY_GROUP:
        # An assigned group, whichever one. authz.enforce has already checked the
        # caller's groups against the stack's actual vocabulary for this field
        # (see the note on _ANY_GROUP above), so the only thing left to refuse
        # here is the empty claim.
        if not _caller_groups(event):
            logger.warning(
                "Forbidden: caller in no group attempted %s (requires an "
                "assigned group)",
                field,
            )
            raise PermissionError(
                f"Unauthorized: {field} requires an assigned group"
            )
        return
    groups = _caller_groups(event)
    if not (set(required).intersection(groups)):
        logger.warning(
            "Forbidden: caller (groups=%s) attempted %s (requires %s)",
            groups,
            field,
            sorted(required),
        )
        raise PermissionError(
            f"Unauthorized: {field} requires one of {sorted(required)}"
        )


def _now_iso() -> str:
    # ISO-8601 in UTC with millisecond precision + 'Z', matching VTL nowISO8601.
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000Z"


def _to_native(obj: Any) -> Any:
    """Convert DynamoDB Decimals to int/float for JSON-friendly returns."""
    if isinstance(obj, list):
        return [_to_native(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _to_native(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    return obj


# Ceiling on a caller-supplied DynamoDB `Limit`. The central validation spec
# (api_validation_spec.json) carries type shapes only — no `maximum` vocabulary —
# so a numeric argument is bounded here or not at all.
_MAX_PAGE_SIZE = 200


def _clamped_limit(requested: Any) -> int:
    """A caller-supplied page size bounded to ``[1, _MAX_PAGE_SIZE]``.

    The lower bound is not cosmetic: DynamoDB rejects ``Limit <= 0`` with a
    ``ValidationException``, which the dispatcher reports as a 500 — a caller
    input error presented as a server fault.
    """
    try:
        value = int(requested)
    except (TypeError, ValueError) as e:
        raise ValueError(f"limit must be an integer, got {requested!r}") from e
    return max(1, min(value, _MAX_PAGE_SIZE))


def _caller_user_id(event: Dict[str, Any]) -> str:
    """Replicate VTL: username -> sub -> 'anonymous'."""
    identity = event.get("identity") or {}
    return identity.get("username") or identity.get("sub") or "anonymous"


def _tracking_table():
    return _dynamodb.Table(os.environ["TRACKING_TABLE_NAME"])


def _discovery_table():
    return _dynamodb.Table(os.environ["DISCOVERY_TABLE_NAME"])


def _agent_table():
    return _dynamodb.Table(os.environ["AGENT_TABLE_NAME"])


# --------------------------------------------------------------------------- #
# Documents (TrackingTableDataSource — DynamoDB-direct under AppSync)
# --------------------------------------------------------------------------- #
def _caller_scope(event: Dict[str, Any]):
    """The caller's configuration scope (``None`` for unrestricted), or a refusal.

    An Admin returns before any lookup. Under ``TenantIsolationMode=Strict`` an
    unscoped non-admin resolves to a scope that matches nothing.
    """
    return document_scope.resolve_caller_scope(
        document_scope.caller_claims(event),
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=_dynamodb,
        cache=_user_scope_cache,
    )


def _get_document(event: Dict[str, Any]) -> Any:
    """GetItem PK="doc#<ObjectKey>", SK="none" — returns the raw item (VTL parity).

    Refused for a scoped caller unless the document's configuration profile is in
    their scope. The row this reads is the document's tracking metadata — section
    and page URIs, class and the model-written class reasoning, reviewer identities
    — so returning it out of scope would hand the caller the keys the object-read
    path's own scope check is there to bound. A scoped caller asking for a key no
    document has is refused with the same message as an out-of-scope one, rather
    than answered ``null``, so the answer does not say whether the key exists.

    A document a Test Studio run submitted (``idp_common.testrun_documents``) is
    refused, with the same message, to a caller who holds no group that has Test
    Studio, and so is a key no document is tracked under, so that neither kind of
    caller can tell a missing key from a withheld one. The answer carries
    ``IsTestRunDocument`` for every caller it is served to.

    Every refusal here decides about the key the caller named, so each is
    ``ResourceAccessDenied`` (``authzControl: "resource"``), the class
    ``document_scope.assert_document_in_scope`` raises for the scope rule too: the
    label is the same whichever rule refused.
    """
    object_key = event["arguments"]["ObjectKey"]
    resp = _tracking_table().get_item(Key={"PK": f"doc#{object_key}", "SK": "none"})
    item = resp.get("Item")
    scope = _caller_scope(event)
    if scope is not None:
        version = document_scope.config_version_of_item(item)
        document_scope.assert_document_in_scope(
            object_key, scope, config_version_of=lambda _key: version
        )
    may_read_test_runs = _may_read_test_runs(event)
    if item is None and not may_read_test_runs:
        # A caller who is withheld test-run documents is refused a key no document
        # is tracked under too, with the same message: answering null for a missing
        # key and refusing one under a run's folder would say which runs exist
        # (document_scope.assert_not_hidden_test_run_document).
        logger.warning(
            "Denied getDocument: no tracked document has that key, and the caller "
            "has no Test Studio role."
        )
        raise ResourceAccessDenied(document_scope.REFUSAL)
    is_test_run = testrun_documents.is_test_run_document(
        object_key, item, testrun_documents.RunRecordLookup(_tracking_table)
    )
    if is_test_run and not may_read_test_runs:
        logger.warning(
            "Denied getDocument: the document was submitted by a Test Studio run, "
            "and the caller has no Test Studio role."
        )
        raise ResourceAccessDenied(document_scope.REFUSAL)
    if item is None:
        return None
    # Computed rather than stored, so the web UI can tell a test-run document from
    # an upload without repeating the rule (it hides Use As Evaluation Baseline,
    # which copyToBaseline refuses for such a document).
    item = dict(_expand_stored_item(item))
    item["IsTestRunDocument"] = is_test_run
    return _to_native(item)


def _expand_stored_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """The row with its compressed page list and review history expanded.

    A document whose page list does not fit the item inline stores it compressed
    (``idp_common.stored_pages.pack_pages``, GitHub #2439), and a long review
    history is folded the same way (``plan_review_history_fit``). The web UI
    reads ``Pages`` and ``HITLReviewHistory`` from this answer.
    """
    from idp_common.stored_pages import expand_stored_item

    return expand_stored_item(item)


def _may_read_test_runs(event: Dict[str, Any]) -> bool:
    """Whether the caller holds a group that has Test Studio (Admin, Author or
    Annotator). A Viewer or Reviewer holding none of them is not shown test-run
    documents."""
    return testrun_documents.may_read_test_run_documents(_caller_groups(event))


def _refuse_scoped_date_partition_read(field: str, event: Dict[str, Any]) -> None:
    """Refuse a raw date-partition read to any caller with a configuration scope.

    These return the tracking table's index rows for a time window as stored — every
    document in it, whatever its profile — and the rows carry the object key and no
    profile, so they cannot be filtered without a second read per row. The web UI
    does not call them (``listDocuments`` is the scope-filtered listing), so a
    scoped caller is refused outright rather than served a filtered page. That
    leaves them available to Admins and, in ``Off`` mode, to unscoped users, exactly
    as before; under strict isolation every non-admin is scoped, so they become
    Admin-only.
    """
    document_scope.refuse_if_scoped(_caller_scope(event), operation=field)


def _list_documents_date_hour(event: Dict[str, Any]) -> Dict[str, Any]:
    _refuse_scoped_date_partition_read("listDocumentsDateHour", event)
    args = event.get("arguments", {})
    now = time.gmtime()
    date = args.get("date") or time.strftime("%Y-%m-%d", now)
    hour = args.get("hour")
    if hour is None:
        hour = now.tm_hour
    hour = int(hour)
    if hour < 0 or hour > 23:
        raise ValueError("Invalid hour parameter - value should be between 0 and 23")
    shard_pad = f"{hour // _SHARD_DIVIDER:02d}"
    hour_pad = f"{hour:02d}"
    resp = _tracking_table().query(
        KeyConditionExpression=Key("PK").eq(f"list#{date}#s#{shard_pad}")
        & Key("SK").begins_with(f"ts#{date}T{hour_pad}"),
    )
    return {
        "Documents": _to_native(resp.get("Items", [])),
        "nextToken": encode_page_token(resp.get("LastEvaluatedKey")),
    }


def _list_documents_date_shard(event: Dict[str, Any]) -> Dict[str, Any]:
    _refuse_scoped_date_partition_read("listDocumentsDateShard", event)
    args = event.get("arguments", {})
    now = time.gmtime()
    date = args.get("date") or time.strftime("%Y-%m-%d", now)
    shard = args.get("shard")
    if shard is None:
        shard = now.tm_hour // _SHARD_DIVIDER
    shard = int(shard)
    if shard >= _SHARDS_IN_DAY or shard < 0:
        raise ValueError(
            f"Invalid shard parameter value - must be positive and less than {_SHARDS_IN_DAY}"
        )
    shard_pad = f"{shard:02d}"
    resp = _tracking_table().query(
        KeyConditionExpression=Key("PK").eq(f"list#{date}#s#{shard_pad}"),
    )
    return {
        "Documents": _to_native(resp.get("Items", [])),
        "nextToken": encode_page_token(resp.get("LastEvaluatedKey")),
    }


# --------------------------------------------------------------------------- #
# Discovery jobs (DiscoveryTableDataSource)
# --------------------------------------------------------------------------- #
# The attribute a discovery job row records its configuration profile in.
_DISCOVERY_JOB_PROFILE_ATTRIBUTE = "version"


def _discovery_job_in_scope(scope, item: Dict[str, Any]) -> bool:
    """Whether a caller with ``scope`` may see or delete this job row.

    The row's profile is the one the job saves its schema into. A row that
    records no profile is outside every scope (fail closed), the rule
    ``scope_allows`` applies to an unstamped document.
    """
    return scope_allows(list(scope), item.get(_DISCOVERY_JOB_PROFILE_ATTRIBUTE))


#: The rows one discovery-table scan reads, and the jobs one list returns.
_DISCOVERY_LIST_PAGE = 50
#: The most scans one listDiscoveryJobs call makes looking for the caller's jobs.
_DISCOVERY_LIST_MAX_SCANS = 20

#: The groups that see and delete every discovery job, whoever started it.
_DISCOVERY_ALL_JOBS_GROUPS = ("Admin",)


def _discovery_job_is_callers(event: Dict[str, Any], item: Dict[str, Any]) -> bool:
    """Whether the caller may see or delete this job row by who started it.

    An Admin may, for every row. Anyone else only for a row whose ``createdBy`` is
    their own verified Cognito ``sub``; a row that records no starter is outside
    that set (fail closed). The ``sub`` comes from the verified claims only.
    """
    if any(group in _DISCOVERY_ALL_JOBS_GROUPS for group in _caller_groups(event)):
        return True
    claims = (event.get("identity") or {}).get("claims") or {}
    caller_sub = caller_sub_from_claims(claims)
    return bool(caller_sub) and item.get("createdBy") == caller_sub


def _list_discovery_jobs(event: Dict[str, Any]) -> Dict[str, Any]:
    """The discovery job rows the caller started, within their configuration scope.

    An Admin sees every row. Anyone else (an Author) sees only the jobs they
    started, since a job row names the documents it read and, once it has run, the
    classes it derived from them. A caller with ``allowedConfigVersions`` sees only
    the rows whose profile is in that scope, too.
    """
    scope = _caller_scope(event)
    table = _discovery_table()
    items: list = []
    start_key = None
    # The filters run after the scan, so one scanned page can hold none of the
    # caller's jobs. The scan carries on until a page's worth is found or the table
    # is exhausted, within a bound, so the panel (which reads one page) shows the
    # caller's jobs rather than an empty list while they exist.
    for _ in range(_DISCOVERY_LIST_MAX_SCANS):
        kwargs: Dict[str, Any] = {"Limit": _DISCOVERY_LIST_PAGE}
        if start_key:
            kwargs["ExclusiveStartKey"] = start_key
        resp = table.scan(**kwargs)
        page = resp.get("Items", [])
        if scope is not None:
            page = [item for item in page if _discovery_job_in_scope(scope, item)]
        items.extend(item for item in page if _discovery_job_is_callers(event, item))
        start_key = resp.get("LastEvaluatedKey")
        if not start_key or len(items) >= _DISCOVERY_LIST_PAGE:
            break
    return {
        "DiscoveryJobs": _to_native(items),
        "nextToken": encode_page_token(start_key),
    }


def _update_discovery_job_status(event: Dict[str, Any]) -> Any:
    args = event.get("arguments", {})
    status = args.get("status")
    if status not in _VALID_DISCOVERY_STATUSES:
        raise ValueError("Invalid status value")

    names = {"#status": "status", "#updatedAt": "updatedAt"}
    values = {":status": status, ":updatedAt": _now_iso()}
    expr = "SET #status = :status, #updatedAt = :updatedAt"

    for fld in _DISCOVERY_OPTIONAL_FIELDS:
        val = args.get(fld)
        if val is not None and val != "":
            names[f"#{fld}"] = fld
            values[f":{fld}"] = val
            expr += f", #{fld} = :{fld}"

    if status in _DISCOVERY_TERMINAL:
        names["#completedAt"] = "completedAt"
        values[":completedAt"] = _now_iso()
        expr += ", #completedAt = :completedAt"

    try:
        # Conditional on the row existing: a job whose row was deleted stays
        # deleted, rather than coming back holding only these status fields.
        resp = _discovery_table().update_item(
            Key={"jobId": args["jobId"]},
            UpdateExpression=expr,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ConditionExpression="attribute_exists(jobId)",
            ReturnValues="ALL_NEW",
        )
    except ClientError as e:
        if _conditional_check_failed(e):
            logger.info("Discovery job row is gone; status not written")
            return None
        raise
    return _to_native(resp.get("Attributes"))


def _conditional_check_failed(error: ClientError) -> bool:
    return (
        error.response.get("Error", {}).get("Code")
        == "ConditionalCheckFailedException"
    )


#: The refusal for deleting a discovery job that is still running.
DISCOVERY_JOB_RUNNING_REFUSAL = (
    "This discovery job is still running. Delete it once it has finished."
)

#: How long a job that has not finished may go without a status write before it is
#: treated as no longer running, so a job whose processing stopped without
#: recording an end can still be deleted. Single-document discovery writes its
#: status at the start of every attempt and before every stage, and an attempt is
#: bounded by the 15-minute Lambda limit and the queue's 15-minute visibility
#: timeout, so a running job is never this quiet. Multi-document discovery writes no
#: status while it analyzes clusters, which can take longer; a job deleted then is
#: deleted for good: the save step saves nothing into the profile for it and no
#: status write recreates its row.
_DISCOVERY_JOB_STALE_SECONDS = 3600


def _discovery_job_running(item: Dict[str, Any], now: float) -> bool:
    """Whether a discovery job row describes work that is still going on."""
    status = item.get("status")
    if not status or status in _DISCOVERY_TERMINAL:
        return False
    stamp = str(item.get("updatedAt") or item.get("createdAt") or "")
    try:
        when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return now - when.timestamp() < _DISCOVERY_JOB_STALE_SECONDS


def _delete_discovery_job(event: Dict[str, Any]) -> bool:
    """Delete a discovery job row, if the caller's configuration scope admits it.

    For a caller with a scope, a row outside the scope, a row recording no profile,
    and a missing row are all refused with the same message, so the answer does not
    say whether another profile's job exists. A caller who is not an Admin is also
    refused, with that message, a job they did not start. A job that is still running is
    refused for every caller (``DISCOVERY_JOB_RUNNING_REFUSAL``): its processing
    would carry on and save its result into the profile regardless.
    """
    job_id = event["arguments"]["jobId"]
    scope = _caller_scope(event)
    table = _discovery_table()
    item = table.get_item(Key={"jobId": job_id}, ConsistentRead=True).get("Item")
    if scope is not None:
        if item is None or not _discovery_job_in_scope(scope, item):
            logger.warning(
                "Denied deleteDiscoveryJob: the job's configuration profile is "
                "outside the caller's allowedConfigVersions."
            )
            raise ResourceAccessDenied(document_scope.REFUSAL)
    if not _discovery_job_is_callers(event, item or {}):
        # The refusal an out-of-scope job gets, for a job another user started and
        # for one that does not exist alike, so it does not say whether one exists.
        # Both branches decide about the job the caller named, so both raise
        # ResourceAccessDenied: the dispatcher labels them alike (authzControl
        # "resource"), and the label says nothing about which branch answered.
        logger.warning("Denied deleteDiscoveryJob: the caller did not start the job.")
        raise ResourceAccessDenied(document_scope.REFUSAL)
    if item is None:
        return True
    # A running job keeps working after its row is deleted, and would still save
    # its result into the profile, so the delete would not do what it says.
    if _discovery_job_running(item, time.time()):
        raise ValueError(DISCOVERY_JOB_RUNNING_REFUSAL)
    status = item.get("status")
    condition: Dict[str, Any] = {"ExpressionAttributeNames": {"#status": "status"}}
    if status:
        condition["ConditionExpression"] = "#status = :status"
        condition["ExpressionAttributeValues"] = {":status": status}
    else:
        condition["ConditionExpression"] = "attribute_not_exists(#status)"
    try:
        # Conditional on the status read above, so a job that started again in
        # between (a blueprint optimization run) is not deleted under it.
        table.delete_item(Key={"jobId": job_id}, **condition)
    except ClientError as e:
        if not _conditional_check_failed(e):
            raise
        # The condition also fails when the row went away after the read above
        # (another delete, or TTL expiry). That is the outcome the caller asked
        # for, so only a row that is still present with another status is refused.
        current = table.get_item(Key={"jobId": job_id}, ConsistentRead=True).get(
            "Item"
        )
        if current is None:
            return True
        raise ValueError(DISCOVERY_JOB_RUNNING_REFUSAL) from None
    return True


# --------------------------------------------------------------------------- #
# Agent jobs (AgentTableDataSource) — user-scoped PK = "agent#<userId>"
# --------------------------------------------------------------------------- #
def _agent_pk(user_id: str) -> str:
    return f"agent#{user_id}"


def _shape_agent_job(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "jobId": item.get("SK"),
        "status": item.get("status"),
        "query": item.get("query"),
        "agentIds": item.get("agentIds"),
        "createdAt": item.get("createdAt"),
        "completedAt": item.get("completedAt"),
        "result": item.get("result"),
        "error": item.get("error"),
        "agent_messages": item.get("agent_messages"),
    }


def _get_agent_job_status(event: Dict[str, Any]) -> Any:
    user_id = _caller_user_id(event)
    resp = _agent_table().get_item(
        Key={"PK": _agent_pk(user_id), "SK": event["arguments"]["jobId"]}
    )
    item = resp.get("Item")
    if not item:
        return None
    return _to_native(_shape_agent_job(item))


#: The operation listAgentJobs' page tokens are sealed for (idp_common.page_tokens).
_AGENT_JOBS_PAGING_OPERATION = "listAgentJobs"
#: The principal a token is bound to when the event carries no verified claims.
_DIRECT_INVOKE_PRINCIPAL = "iam:direct-invoke"


def _token_principal(event: Dict[str, Any]) -> str:
    """The verified caller a page token is bound to (sub, else username, else email)."""
    claims = (event.get("identity") or {}).get("claims") or {}
    return page_tokens.principal_from_claims(claims) or _DIRECT_INVOKE_PRINCIPAL


def _open_agent_jobs_token(token: Any, *, principal: str, user_id: str) -> Dict[str, Any]:
    """The ExclusiveStartKey sealed in ``token``, or ``BAD_CURSOR``.

    The token must have been sealed by this listing for this caller within the last
    hour, and name a key in the caller's own partition. Anything else, including a
    token in the encoded format this listing issued before, is a 400.
    """
    try:
        position = page_tokens.unseal(
            token,
            operation=_AGENT_JOBS_PAGING_OPERATION,
            principal=principal,
            listing={"userId": user_id},
        )
    except page_tokens.PageTokenRefused:
        raise ValueError(PAGE_CURSOR_REFUSAL) from None
    return validate_start_key(
        position.get("k"),
        attributes=("PK", "SK"),
        pinned={"PK": _agent_pk(user_id)},
    )


def _seal_agent_jobs_token(last_key: Any, *, principal: str, user_id: str) -> Any:
    """A sealed token for the query's LastEvaluatedKey (``None`` for none)."""
    if not last_key:
        return None
    return page_tokens.seal(
        {"k": _to_native(last_key)},
        operation=_AGENT_JOBS_PAGING_OPERATION,
        principal=principal,
        listing={"userId": user_id},
    )


def _list_agent_jobs(event: Dict[str, Any]) -> Dict[str, Any]:
    user_id = _caller_user_id(event)
    principal = _token_principal(event)
    args = event.get("arguments", {})
    kwargs: Dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(_agent_pk(user_id)),
        "ScanIndexForward": False,
    }
    # Clamped, not passed through. `Limit` went straight to DynamoDB with no
    # ceiling, and a non-positive value was rejected by DynamoDB with a
    # ValidationException that surfaced to the caller as a 500 rather than a 400.
    if args.get("limit"):
        kwargs["Limit"] = _clamped_limit(args["limit"])
    if args.get("nextToken"):
        # Opened from the sealed token this operation issued to this caller, and
        # only as a position in the caller's own partition.
        kwargs["ExclusiveStartKey"] = _open_agent_jobs_token(
            args["nextToken"], principal=principal, user_id=user_id
        )
    resp = _agent_table().query(**kwargs)
    items = [_shape_agent_job(i) for i in resp.get("Items", [])]
    # listAgentJobs response shape excludes agent_messages in VTL; drop it.
    for it in items:
        it.pop("agent_messages", None)
    return {
        "items": _to_native(items),
        "nextToken": _seal_agent_jobs_token(
            resp.get("LastEvaluatedKey"), principal=principal, user_id=user_id
        ),
    }


def _update_agent_job_status(event: Dict[str, Any]) -> bool:
    args = event.get("arguments", {})
    user_id = args.get("userId")  # VTL uses the explicit userId arg here
    status = args.get("status")

    names = {"#status": "status"}
    values = {":status": status}
    expr = "SET #status = :status"

    if args.get("result"):
        names["#result"] = "result"
        values[":result"] = args["result"]
        expr += ", #result = :result"
    if args.get("error"):
        names["#error"] = "error"
        values[":error"] = args["error"]
        expr += ", #error = :error"
    if status in _AGENT_TERMINAL:
        names["#completedAt"] = "completedAt"
        values[":completedAt"] = _now_iso()
        expr += ", #completedAt = :completedAt"

    resp = _agent_table().update_item(
        Key={"PK": _agent_pk(user_id), "SK": args["jobId"]},
        UpdateExpression=expr,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
        ReturnValues="ALL_NEW",
    )
    return bool(resp.get("Attributes"))


def _delete_agent_job(event: Dict[str, Any]) -> bool:
    user_id = _caller_user_id(event)
    _agent_table().delete_item(
        Key={"PK": _agent_pk(user_id), "SK": event["arguments"]["jobId"]}
    )
    return True


# --------------------------------------------------------------------------- #
# Circuit breaker (disabled-state fallback only)
# --------------------------------------------------------------------------- #
def _get_circuit_breaker_status(_event: Dict[str, Any]) -> Dict[str, Any]:
    """Disabled-state CircuitBreakerStatus. Mirrors circuit_breaker_resolver's
    _format_status({}) when CIRCUIT_BREAKER_ENABLED is false. Only invoked when
    the circuit breaker feature is off (see _HANDLED note); the UI's
    CircuitBreakerBadge hides itself on enabled=false."""
    return {
        "enabled": False,
        "state": None,
        "openedAt": None,
        "lastCheckedAt": None,
        "failureCount": 0,
        "recoveryAttempts": 0,
        "lastError": None,
    }


_DISPATCH = {
    "getDocument": _get_document,
    "getCircuitBreakerStatus": _get_circuit_breaker_status,
    "listDocumentsDateHour": _list_documents_date_hour,
    "listDocumentsDateShard": _list_documents_date_shard,
    "listDiscoveryJobs": _list_discovery_jobs,
    "updateDiscoveryJobStatus": _update_discovery_job_status,
    "deleteDiscoveryJob": _delete_discovery_job,
    "getAgentJobStatus": _get_agent_job_status,
    "listAgentJobs": _list_agent_jobs,
    "updateAgentJobStatus": _update_agent_job_status,
    "deleteAgentJob": _delete_agent_job,
}


def dispatch(field: str, event: Dict[str, Any]) -> Any:
    _enforce_rbac(field, event)
    return _DISPATCH[field](event)
