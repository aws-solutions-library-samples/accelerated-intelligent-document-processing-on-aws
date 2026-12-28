# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Test Set Generator feature API.

Fronted by the host's Cognito JWT authorizer (template.yaml FeatureApi), so this
handler only does application logic. The host web UI's Test Studio calls it, at
the featureApiEndpoint this feature registers. Host Quick Start does not: it sends
jobs straight to the BootstrapQueue, in the shape
contracts/generation-job.schema.json specifies.

Routes
------
Every route requires a group before it reads its body: /generate,
/generate-from-config, /estimate-cost and /suggest-scenario admit Admin and Author;
/jobs, /jobs/{jobId} and /config admit Admin, Author and Annotator, the groups that
can open Test Studio. Any other caller gets 403.

/generate and /generate-from-config also apply the host's profile-write rule to a
caller who is not an Admin, with the caller's configuration scope resolved from the
host UsersTable as the host resolves it (``_caller_writer``): a profile the job
writes a class into must be one the caller may write, and a profile it reads a class
from must be in the caller's scope, or the request gets 403. A prompt-only job names
its profile only once the schema is authored, so every job carries the decision as
``writer`` and the bootstrap processor applies the same rule to the profile it
writes (``idp_common.config.profile_writer``).

POST /generate
    Body (one of):
      - { prompt: str, className?: str, scenario?: str, docCount?: int,
          threshold?: int, augment?: bool } — the processor authors a schema
          from the prompt.
      - { schema: <json-schema obj>, configVersion: str, scenario?: str,
          docCount?: int, threshold?: int, augment?: bool } — preauthored schema.
    Either shape also names its destination: testSetName: str (a new set) or
    testSetId: str (append to an existing one).
    Enqueues a generation job. Returns { jobId }.

POST /generate-from-config
    Body: { versionName: str, className: str, scenario?: str, docCount?: int,
            threshold?: int, augment?: bool } plus testSetName or testSetId
    Reads the class schema from an existing config version and enqueues. Returns
    { jobId }. (The processor resolves the class -> generator schema; see
    bootstrap-processor.)

GET /jobs
    Returns in-flight jobs (PENDING/IN_PROGRESS) so the UI can surface jobs it
    did not itself start (e.g. started from Quick Start).

GET /jobs/{jobId}
    Returns the BootstrapTrackingTable row for a job (status, message, etc.).

POST /estimate-cost
    Body: { docCount: int, threshold?: int }. Returns { estimate: {...} } with a
    rough cost/time band for the run.

POST /suggest-scenario
    Body: { className?: str, versionName?: str, prompt?: str }. Returns
    { suggestions: [str, ...] } — short scenario themes proposed via Bedrock.

GET /config
    Returns lightweight UI config (featureId, version) for the feature page.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from idp_common.cognito_groups import groups_from_claim
from idp_common.config import profile_writer
from idp_common.config_scope import (
    STRICT_UNSCOPED_DENY,
    ScopeLookupError,
    caller_email_from_claims,
    caller_sub_from_claims,
    find_scope_row,
    normalize_scope,
)

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_QUEUE_URL = os.environ.get("BOOTSTRAP_QUEUE_URL", "")
_TRACKING_TABLE = os.environ.get("BOOTSTRAP_TRACKING_TABLE", "")
_HOST_TRACKING_TABLE = os.environ.get("HOST_TRACKING_TABLE", "")
_CONFIG_TABLE = os.environ.get("CONFIGURATION_TABLE_NAME", "")
_FEATURE_VERSION = os.environ.get("FEATURE_VERSION", "")
_USERS_TABLE = os.environ.get("USERS_TABLE_NAME", "")
# The host's TenantIsolationMode and TenantGrantSource, read at run time from the
# SSM parameters the host publishes rather than from variables set at deploy time,
# because the host's values could then never change once this stack imported them.
TENANT_ISOLATION_MODE_PARAMETER = os.environ.get("TENANT_ISOLATION_MODE_PARAMETER", "")
TENANT_GRANT_SOURCE_PARAMETER = os.environ.get("TENANT_GRANT_SOURCE_PARAMETER", "")
#: The suggestion model when ``SUGGEST_MODEL_ID`` is unset or empty: Claude Sonnet
#: 4.6, the model the generator itself falls back to. ``template.yaml`` sets it from
#: the ``GeneratorModelId`` parameter, whose default is empty, so a deployed stack
#: reaches this unless an operator names a model. A ``us.`` profile cannot be
#: invoked from an EU Region, so the Region family's own profile is used there.
#: The row is a copy of ``idp_common.regional_models``' for the same id, held equal
#: to it by ``lib/idp_common_pkg/tests/unit/test_geographic_fallbacks.py``. Canada
#: keeps the ``us.`` profile, which is callable there.
_DEFAULT_SUGGEST_MODEL_ID = "us.anthropic.claude-sonnet-4-6"
_REGIONAL_SUGGEST_MODEL_IDS = {"eu-": "eu.anthropic.claude-sonnet-4-6"}


def _regional_suggest_model_id() -> str:
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""
    for prefix, model_id in _REGIONAL_SUGGEST_MODEL_IDS.items():
        if region.startswith(prefix):
            return model_id
    return _DEFAULT_SUGGEST_MODEL_ID


_SUGGEST_MODEL_ID = os.environ.get("SUGGEST_MODEL_ID") or _regional_suggest_model_id()

_sqs = boto3.client("sqs")
_dynamodb = boto3.resource("dynamodb")
_bedrock = boto3.client("bedrock-runtime")
_ssm: Any = None


def _resp(status: int, body: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=str),
    }


def _enqueue(message: Dict[str, Any]) -> str:
    job_id = message["jobId"]
    _sqs.send_message(QueueUrl=_QUEUE_URL, MessageBody=json.dumps(message))
    return job_id


MAX_DOC_COUNT = 100
MIN_THRESHOLD = 1
MAX_THRESHOLD = 10


class _BadRequest(Exception):
    """Raised for invalid request fields; surfaced as a 400."""


class _Forbidden(Exception):
    """Raised when the caller lacks the required Cognito group; surfaced as 403."""


_WRITE_GROUPS = ("Admin", "Author")
_TEST_STUDIO_GROUPS = ("Admin", "Author", "Annotator")


def _caller_groups(event: Dict[str, Any]) -> list:
    """Cognito groups from the HTTP API JWT authorizer claims.

    Read with the host's parser, ``idp_common.cognito_groups.groups_from_claim``,
    so the bracketed form and a malformed claim read exactly as they do on the
    host.
    """
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    ) or {}
    return groups_from_claim(claims.get("cognito:groups"))


def _require_write_group(event: Dict[str, Any]) -> None:
    """Generation and the generate form's helpers: the groups that can create a set."""
    if not any(g in _WRITE_GROUPS for g in _caller_groups(event)):
        raise _Forbidden("generating test sets requires the Admin or Author group")


def _require_test_studio_group(event: Dict[str, Any]) -> None:
    """Job progress and the feature's own details: the groups Test Studio serves.

    The same groups as the host's ``TEST_STUDIO_GROUPS``, since Test Studio's lists are
    what poll these routes.
    """
    if not any(g in _TEST_STUDIO_GROUPS for g in _caller_groups(event)):
        raise _Forbidden(
            "reading generation jobs requires the Admin, Author or Annotator group"
        )


_EXTERNAL_GRANT_SOURCES = ("IdpClaim", "Api")
_ISOLATION_STRICT = "Strict"
_HOST_MODE_TTL_SECONDS = 60.0
_host_mode_cache: Dict[str, Any] = {}


def _host_parameter(name: str, cache_key: str, closed: Any, read: Any) -> Any:
    """A host SSM parameter's meaning, cached for ``_HOST_MODE_TTL_SECONDS``.

    ``read`` maps the stored value to its meaning. Fails CLOSED: a parameter that
    exists but cannot be read (denied, throttled, unreachable) answers ``closed``
    and is not cached, so it is retried on the next request. A parameter that does
    not exist is a host from before it existed, which has no such setting, and so
    is ``read(None)``; so is an unwired variable, which the template always sets.
    """
    global _ssm
    if not name:
        return read(None)
    now = time.time()
    cached = _host_mode_cache.get(cache_key)
    if cached and now - cached[1] < _HOST_MODE_TTL_SECONDS:
        return cached[0]
    try:
        if _ssm is None:
            _ssm = boto3.client("ssm")
        value = read(_ssm.get_parameter(Name=name)["Parameter"]["Value"])
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        if code != "ParameterNotFound":
            logger.warning(
                "Could not read the host parameter %s (%s); failing closed",
                cache_key,
                code or type(exc).__name__,
            )
            return closed
        value = read(None)
    _host_mode_cache[cache_key] = (value, now)
    return value


def _unscoped_is_denied() -> bool:
    """Whether the host denies a caller with no scope: strict tenant isolation, or
    tenants granted by an IdP claim or an entitlement push (TenantGrantSource)."""
    strict = _host_parameter(
        TENANT_ISOLATION_MODE_PARAMETER,
        "tenant-isolation-mode",
        True,
        lambda value: value == _ISOLATION_STRICT,
    )
    external = _host_parameter(
        TENANT_GRANT_SOURCE_PARAMETER,
        "tenant-grant-source",
        True,
        lambda value: value in _EXTERNAL_GRANT_SOURCES,
    )
    return bool(strict or external)


def _caller_allowed_versions(claims: Dict[str, Any]) -> Optional[list]:
    """The caller's configuration scope from the host UsersTable, failing CLOSED.

    The row is found with the host's own lookup (``find_scope_row``): the
    ``SUB#<sub>`` pointer first, then every ``EmailIndex`` page for the ``email``
    claim. ``None`` is unrestricted, except where the host denies an unscoped
    caller, which gets ``[STRICT_UNSCOPED_DENY]``, a scope no profile matches. So
    does a caller whose row records a different Cognito ``sub`` there, because that
    row's scope is another account's grant. Raises ``ScopeLookupError`` whenever the
    scope cannot be evaluated, which the routes turn into a 403.
    """
    email = caller_email_from_claims(claims)
    caller_sub = caller_sub_from_claims(claims)
    if not email and not caller_sub:
        raise ScopeLookupError("no caller email or sub in JWT claims")
    if not _USERS_TABLE:
        raise ScopeLookupError("USERS_TABLE_NAME not configured")
    try:
        row = find_scope_row(_dynamodb.Table(_USERS_TABLE), email, caller_sub)
    except Exception as exc:  # noqa: BLE001
        logger.warning("User scope lookup failed on the host UsersTable: %s", exc)
        raise ScopeLookupError(str(exc)) from exc
    if row is None and not email:
        raise ScopeLookupError("no caller email, and no row records this caller's sub")
    unscoped_denied = _unscoped_is_denied()
    recorded_sub = str((row or {}).get("cognitoSub") or "").strip()
    if caller_sub and recorded_sub and recorded_sub != caller_sub:
        if unscoped_denied:
            logger.warning(
                "A host UsersTable row found for the caller records a different "
                "Cognito sub; denying"
            )
            return [STRICT_UNSCOPED_DENY]
        logger.warning(
            "A host UsersTable row found for the caller records a different "
            "Cognito sub; its scope is being applied"
        )
    scope = normalize_scope(row.get("allowedConfigVersions")) if row else None
    if scope is None and unscoped_denied:
        return [STRICT_UNSCOPED_DENY]
    return scope


def _caller_writer(event: Dict[str, Any]) -> Dict[str, Any]:
    """The caller's authority to write a profile, carried on every job as ``writer``.

    An Admin is never looked up. Anyone else carries their resolved scope; a scope
    that cannot be resolved refuses the request.
    """
    if "Admin" in _caller_groups(event):
        return profile_writer.writer_decision(admin=True, scope=None)
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    ) or {}
    try:
        scope = _caller_allowed_versions(claims)
    except ScopeLookupError as exc:
        logger.warning("Refusing generation: the caller's scope is unknown (%s)", exc)
        raise _Forbidden(
            "your configuration scope could not be read, so no generation job was "
            "started; try again"
        ) from exc
    return profile_writer.writer_decision(admin=False, scope=scope)


def _profile_write_refusal(profile: str, writer: Dict[str, Any]) -> Optional[str]:
    """The host's profile-write rule for ``writer`` on ``profile`` (None = allowed)."""
    if writer.get("admin") is True:
        return None
    from idp_common.config.configuration_manager import ConfigurationManager

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    return profile_writer.write_refusal(
        profile, writer, config_manager=ConfigurationManager(region=region)
    )


def _int_field(body: Dict[str, Any], name: str, default: int, lo: int, hi: int) -> int:
    raw = body.get(name, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise _BadRequest(f"{name} must be an integer")
    if value < lo or value > hi:
        raise _BadRequest(f"{name} must be between {lo} and {hi}")
    return value


_NAME_RE = re.compile(r"^[a-zA-Z0-9\s_-]+$")


def _test_set_dest(body: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve the generated-docs destination test set from the request.

    Either testSetId (append to an existing set) or testSetName (create a new
    one). The id is derived from the name with the host's rule so it matches the
    console (name.replace(' ', '-').lower()). Returns testSetId/testSetName/append
    fields to merge into the SQS message. Validation only: a new set's id is
    claimed by :func:`_reserve_test_set`, once the rest of the request is valid.
    """
    existing_id = (body.get("testSetId") or "").strip()
    if existing_id:
        if len(existing_id) > 50 or not _NAME_RE.match(existing_id):
            raise _BadRequest("testSetId contains invalid characters")
        return {"testSetId": existing_id, "testSetName": existing_id, "append": True}
    name = (body.get("testSetName") or "").strip()
    if not name:
        raise _BadRequest("testSetName or testSetId is required")
    if len(name) > 50 or not _NAME_RE.match(name):
        raise _BadRequest(
            "testSetName may contain only letters, numbers, spaces, hyphens, and "
            "underscores (max 50 characters)"
        )
    new_id = name.replace(" ", "-").lower()
    return {"testSetId": new_id, "testSetName": name, "append": False}


def _reserve_test_set(dest: Dict[str, Any]) -> None:
    """Create a new set's host record, refusing an id that already has one.

    The record is the claim on the id: written conditionally, so two requests for
    the same new name, or this one and a Test Studio create, cannot both proceed —
    the second is refused with the host resolver's own 400 rather than generating
    into the first one's folder. A read-then-enqueue check could not do that, and
    when its read failed it let the request through. Any failure other than the
    refusal propagates, so the request fails instead of proceeding unchecked.

    The record has the shape the processor's ``_register_test_set`` writes, whose
    ``if_not_exists`` clauses then leave it as written, plus ``generatorJobId``:
    the processor writes into a claimed set, or fails it, only while the record
    still names its job, so a redelivered job cannot take over a set created under
    the id after this one was deleted. UpdateItem rather than
    PutItem because that is the action this function is granted on the host table.
    """
    if dest["append"]:
        return
    if not _HOST_TRACKING_TABLE:
        raise RuntimeError("HOST_TRACKING_TABLE is not configured")
    test_set_id = dest["testSetId"]
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    try:
        _dynamodb.Table(_HOST_TRACKING_TABLE).update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression=(
                "SET #status = :status, #statusUpdatedAt = :now, "
                "#itemType = :itemType, #id = :id, #name = :name, "
                "#createdAt = :now, #iet = :now, #description = :description, "
                "#claim = :claim"
            ),
            ConditionExpression="attribute_not_exists(PK)",
            ExpressionAttributeNames={
                "#status": "status",
                "#statusUpdatedAt": "statusUpdatedAt",
                "#itemType": "ItemType",
                "#id": "id",
                "#name": "name",
                "#createdAt": "createdAt",
                "#iet": "InitialEventTime",
                "#description": "description",
                "#claim": "generatorJobId",
            },
            ExpressionAttributeValues={
                ":claim": dest["jobId"],
                ":status": "GENERATING",
                ":now": now,
                ":itemType": "testset",
                ":id": test_set_id,
                ":name": dest["testSetName"],
                ":description": "Generated by Test Set Generator",
            },
        )
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise _BadRequest(f"A test set with id '{test_set_id}' already exists")
        raise


def _enqueue_job(message: Dict[str, Any]) -> str:
    """Claim a new destination set, then enqueue; release the claim if the send fails.

    Only after every other field is validated, so a refused request claims nothing.
    """
    dest = {k: message[k] for k in ("jobId", "testSetId", "testSetName", "append")}
    _reserve_test_set(dest)
    # Tells the processor the record is this job's claim (see its CLAIM_ATTRIBUTE),
    # as opposed to a message queued before the API claimed ids.
    message["claimed"] = not dest["append"]
    try:
        return _enqueue(message)
    except Exception:
        if not dest["append"]:
            _release_host_test_set(
                dest["testSetId"], "The generation job could not be queued"
            )
        raise


_TEST_SET_FIELDS = ("testSetId", "testSetName")
_GENERATE_TEXT_FIELDS = ("prompt", "className", "configVersion", "scenario")
_FROM_CONFIG_TEXT_FIELDS = ("versionName", "className", "scenario")
_SUGGEST_TEXT_FIELDS = ("className", "versionName", "prompt")


def _require_body_shape(
    body: Dict[str, Any],
    text_fields: Tuple[str, ...],
    object_fields: Tuple[str, ...] = (),
) -> None:
    """Refuse a body whose named fields are present with the wrong JSON type.

    The generate routes call this before the destination test set is reserved, so
    a refused body leaves nothing behind. The fields it guards become the job
    fields that ``contracts/generation-job.schema.json`` declares: an object for
    ``preauthoredSchema``, strings for the rest.
    """
    if not isinstance(body, dict):
        raise _BadRequest("the request body must be a JSON object")
    for name in object_fields:
        value = body.get(name)
        if value is not None and not isinstance(value, dict):
            raise _BadRequest(f"{name} must be a JSON object")
    for name in text_fields:
        value = body.get(name)
        if value is not None and not isinstance(value, str):
            raise _BadRequest(f"{name} must be a string")


def _handle_generate(body: Dict[str, Any], writer: Dict[str, Any]) -> Dict[str, Any]:
    # Two shapes: a natural-language prompt (the processor authors a schema), or
    # a preauthored schema + target version. Require one or the other.
    _require_body_shape(
        body, _GENERATE_TEXT_FIELDS + _TEST_SET_FIELDS, object_fields=("schema",)
    )
    prompt = (body.get("prompt") or "").strip()
    schema = body.get("schema")
    if not prompt and not schema:
        return _resp(400, {"error": "either prompt or schema is required"})

    message = {
        "jobId": uuid.uuid4().hex,
        "prompt": prompt,
        "className": body.get("className"),
        "docCount": _int_field(body, "docCount", 3, 1, MAX_DOC_COUNT),
        "threshold": _int_field(body, "threshold", 7, MIN_THRESHOLD, MAX_THRESHOLD),
        "augment": bool(body.get("augment", False)),
        "scenario": (body.get("scenario") or "").strip(),
        "generateDocs": True,
        "writer": writer,
        **_test_set_dest(body),
    }
    if schema:
        # Preauthored path — the processor uses the schema as-is and writes it
        # into targetVersion (defaults to a bootstrap-<class> version otherwise).
        target = body.get("configVersion")
        message["preauthoredSchema"] = schema
        message["targetVersion"] = target
        if target:
            # Before the destination test set is claimed, so a refusal leaves
            # nothing behind. A job with no target writes bootstrap-<class>, which
            # the processor checks once it has the name.
            refusal = _profile_write_refusal(target, writer)
            if refusal:
                raise _Forbidden(refusal)
    return _resp(202, {"jobId": _enqueue_job(message)})


def _handle_generate_from_config(
    body: Dict[str, Any], writer: Dict[str, Any]
) -> Dict[str, Any]:
    _require_body_shape(body, _FROM_CONFIG_TEXT_FIELDS + _TEST_SET_FIELDS)
    version_name = body.get("versionName")
    class_name = body.get("className")
    if not version_name or not class_name:
        return _resp(400, {"error": "versionName and className are required"})
    refusal = profile_writer.read_refusal(version_name, writer)
    if refusal:
        raise _Forbidden(refusal)
    message = {
        "jobId": uuid.uuid4().hex,
        "prompt": "",
        "targetVersion": version_name,
        "className": class_name,
        "configVersion": version_name,
        "docCount": _int_field(body, "docCount", 3, 1, MAX_DOC_COUNT),
        "threshold": _int_field(body, "threshold", 7, MIN_THRESHOLD, MAX_THRESHOLD),
        "augment": bool(body.get("augment", False)),
        "scenario": (body.get("scenario") or "").strip(),
        "generateDocs": True,
        # The processor reads the class from this version and builds the
        # generator schema (schema_bridge.config_class_to_generator_schema).
        "fromExistingConfig": True,
        "writer": writer,
        **_test_set_dest(body),
    }
    return _resp(202, {"jobId": _enqueue_job(message)})


def _estimate_cost(count: int, threshold: int) -> Dict[str, Any]:
    per_doc_usd = 1.75 if threshold <= 7 else 4.0
    per_doc_min = 7.0 if threshold <= 7 else 12.0
    return {
        "documents": count,
        "estimated_usd_low": round(per_doc_usd * count, 2),
        "estimated_usd_high": round(per_doc_usd * count * 2.5, 2),
        "estimated_minutes_low": round(per_doc_min * count / max(1, min(count, 3)), 1),
        "estimated_minutes_high": round(per_doc_min * count, 1),
        "note": "Estimates; actual cost depends on document complexity and retries.",
    }


def _handle_estimate_cost(body: Dict[str, Any]) -> Dict[str, Any]:
    count = _int_field(body, "docCount", 3, 1, MAX_DOC_COUNT)
    threshold = _int_field(body, "threshold", 7, MIN_THRESHOLD, MAX_THRESHOLD)
    return _resp(200, {"estimate": _estimate_cost(count, threshold)})


def _handle_suggest_scenario(body: Dict[str, Any]) -> Dict[str, Any]:
    _require_body_shape(body, _SUGGEST_TEXT_FIELDS)
    class_name = (body.get("className") or "").strip()
    version_name = (body.get("versionName") or "").strip()
    prompt = (body.get("prompt") or "").strip()
    subject = class_name or prompt or "documents"
    ask = (
        "You help create diverse synthetic test documents. Propose 3 short, "
        "distinct scenario themes (each under 12 words) for generating varied "
        f"examples of: {subject}."
    )
    if version_name:
        ask += f" These belong to configuration version '{version_name}'."
    ask += (
        " A scenario is a high-level theme (e.g. 'small-business owners in "
        "retail', 'travel-heavy expense reports'). Return ONLY a JSON array of "
        "3 strings, no prose."
    )
    resp = _bedrock.invoke_model(
        modelId=_SUGGEST_MODEL_ID,
        body=json.dumps(
            {
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": 300,
                "messages": [{"role": "user", "content": ask}],
            }
        ),
    )
    payload = json.loads(resp["body"].read())
    text = "".join(
        block.get("text", "")
        for block in payload.get("content", [])
        if isinstance(block, dict)
    ).strip()
    suggestions = _parse_suggestions(text)
    return _resp(200, {"suggestions": suggestions})


def _parse_suggestions(text: str) -> list:
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end != -1 and end > start:
        try:
            arr = json.loads(text[start : end + 1])
            return [str(s).strip() for s in arr if str(s).strip()][:3]
        except json.JSONDecodeError:
            pass
    lines = [line.strip("-*• ").strip() for line in text.splitlines() if line.strip()]
    return [line for line in lines if line][:3]


# How long a running job may go without a heartbeat before it is presumed dead. The
# runtime pulses once a minute, so this is generous — it only has to exceed a pause in
# heartbeat writes, not a pause in progress (a long augmentation stage completes no
# documents for an hour but still pulses).
STALE_HEARTBEAT_MINUTES = int(os.environ.get("STALE_HEARTBEAT_MINUTES", "15"))


def _log_cleanup_failure(what: str, exc: BaseException) -> None:
    """Log a failed cleanup write at a level that matches what it means.

    A refused condition is the expected outcome of losing a race — the record moved on
    without us — so it stays quiet. Anything else is a real fault, and AccessDenied
    especially: a missing IAM grant is permanent, affects every call, and shipped once
    already precisely because it hid at info level among condition failures.
    """
    code = ""
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
    if code == "ConditionalCheckFailedException":
        logger.info("%s: the record moved on first", what)
        return
    logger.warning("%s: %s", what, exc, exc_info=True)


def _release_host_test_set(test_set_id: Optional[str], error: str) -> None:
    """Move a host test-set record off GENERATING after its job was reaped.

    Conditional on GENERATING, so a set that finished — or one the host reaper already
    handled — is never touched. Best-effort: this is cleanup, not the reap itself.
    """
    if not (_HOST_TRACKING_TABLE and test_set_id):
        return
    try:
        _dynamodb.Table(_HOST_TRACKING_TABLE).update_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
            UpdateExpression="SET #s = :failed, #e = :error",
            ConditionExpression="#s = :generating",
            ExpressionAttributeNames={"#s": "status", "#e": "error"},
            ExpressionAttributeValues={
                ":failed": "FAILED",
                ":generating": "GENERATING",
                ":error": error,
            },
        )
        logger.warning("Released host test set %s after reaping its job", test_set_id)
    except Exception as e:  # noqa: BLE001 — cleanup must not fail the list
        _log_cleanup_failure(f"Did not release host test set {test_set_id}", e)


def _reap_dead_jobs(table, jobs):
    """Fail jobs whose runtime stopped heartbeating.

    The runtime's own watchdog cannot cover this: it runs *inside* the container, so a
    container killed mid-stage (augmentation is the memory-hungry one) leaves the job
    IN_PROGRESS with nothing alive to fail it. Observed on a dev stack — the UI showed
    "generating" for 68 minutes after the runtime had gone silent, and would have shown
    it indefinitely, across reloads, because the state is a database record rather than
    anything client-side.

    Jobs with no heartbeat at all are left alone: they predate heartbeating, and
    presuming those dead would fail live work.
    """
    now = datetime.now(timezone.utc)
    for job in jobs:
        if job.get("status") != "IN_PROGRESS":
            continue
        beat = job.get("heartbeatAt")
        if not beat:
            continue
        try:
            last = datetime.fromisoformat(str(beat).replace("Z", "+00:00"))
        except ValueError:
            continue
        idle_min = (now - last).total_seconds() / 60
        if idle_min < STALE_HEARTBEAT_MINUTES:
            continue
        message = (
            f"Generation runtime stopped responding {int(idle_min)} minutes ago "
            "(no heartbeat); the container was most likely terminated mid-run"
        )
        try:
            table.update_item(
                Key={"jobId": job["jobId"]},
                UpdateExpression=(
                    "SET #s = :failed, statusMessage = :m, errorMessage = :m"
                ),
                # Only ever moves a still-running job, so a status the runtime wrote
                # in the meantime wins.
                ConditionExpression="#s = :running",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":failed": "FAILED",
                    ":running": "IN_PROGRESS",
                    ":m": message,
                },
            )
            # Only after the write lands, so a job that reported in between the read
            # and the write is not described to the caller as failed.
            job["status"] = "FAILED"
            job["statusMessage"] = message
            job["errorMessage"] = message
            logger.warning("Reaped dead job %s: %s", job["jobId"], message)
            # The job list is not what the user sees spinning: Test Studio renders the
            # host test-set record's GENERATING. The host has its own reaper, but its
            # window has to sit above the runtime's ~8h ceiling, so on its own the
            # spinner outlives the failed job by hours. Clearing it here — where a
            # heartbeat has already proven the runtime dead — is the difference between
            # 15 minutes and half a day.
            _release_host_test_set(job.get("testSetId"), message)
        except Exception as e:  # noqa: BLE001 — reaping must not fail the list
            _log_cleanup_failure(f"Could not reap job {job.get('jobId')}", e)


def _handle_list_active_jobs() -> Dict[str, Any]:
    if not _TRACKING_TABLE:
        return _resp(500, {"error": "tracking table not configured"})
    table = _dynamodb.Table(_TRACKING_TABLE)
    jobs = []
    kwargs = {"FilterExpression": Attr("status").is_in(["PENDING", "IN_PROGRESS"])}
    while True:
        page = table.scan(**kwargs)
        jobs.extend(page.get("Items", []))
        key = page.get("LastEvaluatedKey")
        if not key:
            break
        kwargs["ExclusiveStartKey"] = key
    # The UI polls this, so it is the natural place to notice a runtime that died.
    _reap_dead_jobs(table, jobs)
    return _resp(200, {"jobs": jobs})


def _handle_get_job(job_id: str) -> Dict[str, Any]:
    if not _TRACKING_TABLE:
        return _resp(500, {"error": "tracking table not configured"})
    table = _dynamodb.Table(_TRACKING_TABLE)
    item = table.get_item(Key={"jobId": job_id}).get("Item")
    if not item:
        return _resp(404, {"error": "job not found", "jobId": job_id})
    return _resp(200, {"job": item})


def lambda_handler(event: Dict[str, Any], _context: Any) -> Dict[str, Any]:
    method = (
        event.get("requestContext", {}).get("http", {}).get("method")
        or event.get("httpMethod")
        or "GET"
    )
    raw_path = event.get("rawPath") or event.get("path") or "/"
    # Strip the API Gateway stage prefix if present.
    path = raw_path.rstrip("/") or "/"
    logger.info("%s %s", method, path)

    try:
        if method == "POST" and path.endswith("/generate"):
            _require_write_group(event)
            return _handle_generate(
                json.loads(event.get("body") or "{}"), _caller_writer(event)
            )
        if method == "POST" and path.endswith("/generate-from-config"):
            _require_write_group(event)
            return _handle_generate_from_config(
                json.loads(event.get("body") or "{}"), _caller_writer(event)
            )
        if method == "POST" and path.endswith("/estimate-cost"):
            _require_write_group(event)
            return _handle_estimate_cost(json.loads(event.get("body") or "{}"))
        if method == "POST" and path.endswith("/suggest-scenario"):
            _require_write_group(event)
            return _handle_suggest_scenario(json.loads(event.get("body") or "{}"))
        if method == "GET" and "/jobs/" in path:
            _require_test_studio_group(event)
            return _handle_get_job(path.rsplit("/jobs/", 1)[-1])
        if method == "GET" and path.endswith("/jobs"):
            _require_test_studio_group(event)
            return _handle_list_active_jobs()
        if method == "GET" and path.endswith("/config"):
            _require_test_studio_group(event)
            return _resp(
                200, {"featureId": "idp-data-generator", "version": _FEATURE_VERSION}
            )
        return _resp(404, {"error": f"no route for {method} {path}"})
    except json.JSONDecodeError:
        return _resp(400, {"error": "invalid JSON body"})
    except _BadRequest as exc:
        return _resp(400, {"error": str(exc)})
    except _Forbidden as exc:
        return _resp(403, {"error": str(exc)})
    except Exception:  # noqa: BLE001
        logger.exception("feature-api error")
        return _resp(500, {"error": "internal error"})
