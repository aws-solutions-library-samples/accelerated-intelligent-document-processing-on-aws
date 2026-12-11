# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Document ingest: the one place a document is admitted to the pipeline.

This function handles **two** EventBridge event types, and which one arrives
decides what it does:

* ``Object Created`` on the input bucket — an upload. With malware scanning
  disabled (the default) this is the whole story: record the document and send it
  to SQS, exactly as it always has.
* ``GuardDuty Malware Protection Object Scan Result`` — a scan verdict. Only
  delivered when the ``MalwareScanning`` stack parameter is not ``DISABLED``, and
  this is what admits or refuses the document.

With scanning enabled the upload path stops short of SQS and parks the document
in ``MALWARE_SCANNING``; the verdict path moves it to ``QUEUED``, ``QUARANTINED``
or ``MALWARE_SCAN_FAILED``. A held document can also be aborted, which a later
clean verdict does not undo and a refusing one still overrides. **Gating here rather than inside the Step Functions
workflow is the point**: a refused document never starts an execution, so its
bytes never reach OCR, page rendering or Bedrock, and it never occupies a
concurrency slot while an asynchronous scan runs.

Both paths share one enqueue implementation on purpose. It carries the #719
stale-output purge, the S3-metadata read that resolves
``config-version``/``submission-source``/``test-set-id``/forced class, the
active-profile fallback, the X-Ray annotation and the TTL calculation — none of
which should exist twice.
"""

import dataclasses
import json
import logging
import os
from datetime import datetime, timedelta, timezone

import boto3
from aws_xray_sdk.core import patch_all, xray_recorder
from botocore.exceptions import ClientError

from idp_common.attribute_lookup import IndexedKeysStore
from idp_common.config.attribute_mappings import AttributeMappingStore
from idp_common.config.configuration_manager import ConfigurationManager
from idp_common.config.prefix_mappings import (
    SOURCE_REJECTED,
    PrefixMappingStore,
    is_internal_producer,
    resolve_config_assignment,
)
from idp_common.config.tenants import (
    TenantStore,
    ingest_rejection_reason,
    is_strict_isolation,
)
from idp_common.docs_service import create_document_service
from idp_common.document_attributes import ISSUE_ATTRIBUTES_DROPPED, is_sidecar_key
from idp_common.document_history import (
    DocumentHistoryEntry,
    carry_before_row_replaced,
    history_store_from_env,
)
from idp_common.document_versions import delete_current_output_objects
from idp_common.job_completion import finalize_job_file, parse_job_document_id
from idp_common.job_service import create_job_service
from idp_common.models import (
    Document,
    ProcessingIssue,
    Status,
    serialize_issue_list,
)
from idp_common.run_plan.models import RunKind, RunPlan
from idp_common.run_plan.sender import EVENT_DOCUMENT_QUEUED, send_run
from idp_common.testrun_status import RUN_STATUS_TERMINAL
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

# Patch AWS SDK calls for X-Ray tracing
patch_all()

# Configure logging
logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)
# Get LOG_LEVEL from environment variable with INFO as default

# Initialize clients
sqs = boto3.client("sqs")
s3 = boto3.client("s3")
sns = boto3.client("sns")
cloudwatch = boto3.client("cloudwatch")
# Used only to hand a completed /Jobs batch to `job_tracker` for zipping — see
# `_delegate_job_results`. Created at import like the rest so the client is
# reused across invocations rather than built on a rare path.
lambda_client = boto3.client("lambda")
document_service = create_document_service()
job_service = create_job_service()
queue_url = os.environ["QUEUE_URL"]
retentionDays = int(os.environ["DATA_RETENTION_IN_DAYS"])
# Matches queue_processor's namespace so both concurrency and ingest
# telemetry share the same operator-facing surface.
METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "IDP")

# --- Malware scanning (GuardDuty Malware Protection for S3) ------------------

#: ``DISABLED`` | ``GATE_ONLY`` | ``CREATE_PLAN``. Only the distinction between
#: DISABLED and the rest matters here: who *created* the GuardDuty plan changes
#: nothing about reading its verdicts.
MALWARE_SCANNING_MODE = os.environ.get("MALWARE_SCANNING", "DISABLED")
MALWARE_SCANNING_ENABLED = MALWARE_SCANNING_MODE.upper() != "DISABLED"

#: Stack-level ceiling on the config policy. A deployer who has not opted in here
#: cannot have unscannable documents admitted by a config edit alone — the config
#: knob is Admin-editable in the web UI, this is not.
ALLOW_UNSCANNABLE_CEILING = os.environ.get(
    "ALLOW_UNSCANNABLE", "false"
).strip().lower() in (
    "1",
    "true",
    "yes",
    "y",
    "on",
)

ALERTS_TOPIC_ARN = os.environ.get("ALERTS_TOPIC_ARN", "")
INPUT_BUCKET = os.environ.get("INPUT_BUCKET", "")
#: The workflow intake root (``workflow-intake/`` when workflows are enabled, empty
#: otherwise). An object under it is not a document of its own: a workflow trigger
#: starts a case for it, and the case's ``run_profile`` step submits a copy under
#: ``workflows/``, which is the one processed. Processing it here as well would run it
#: twice (``idp_common.workflows.triggers``).
WORKFLOW_INTAKE_PREFIX = os.environ.get("WORKFLOW_INTAKE_PREFIX", "")
#: The workflow records root (``workflow-records/`` when workflows are enabled, empty
#: otherwise). An object under it is a JSON record that a workflow lookup step reads,
#: not a document, so it is not processed.
WORKFLOW_RECORDS_PREFIX = os.environ.get("WORKFLOW_RECORDS_PREFIX", "")
CONFIG_TABLE = os.environ.get("CONFIG_TABLE", "")

S3_OBJECT_CREATED_DETAIL_TYPE = "Object Created"
GUARDDUTY_SCAN_RESULT_DETAIL_TYPE = "GuardDuty Malware Protection Object Scan Result"

#: GuardDuty PUTs this object into a protected bucket to prove it can write, and
#: it lands as an ordinary ``Object Created`` event. Without this skip it becomes
#: a phantom document in the UI — one per stack, and one more every time the plan
#: revalidates. Skipped unconditionally rather than only when scanning is enabled,
#: because in ``GATE_ONLY`` the plan is managed outside this stack and may be
#: attached (and so write its probe) at any time.
MALWARE_VALIDATION_OBJECT_KEY = "malware-protection-resource-validation-object"

#: GuardDuty's two decisive verdicts. Everything else — ``UNSUPPORTED``,
#: ``ACCESS_DENIED``, ``FAILED``, and any value added to the API later — means
#: "no verdict", and is handled by the fail-closed branch in
#: :func:`decide_admission`.
SCAN_STATUS_COMPLETED = "COMPLETED"
SCAN_RESULT_CLEAN = "NO_THREATS_FOUND"
SCAN_RESULT_THREATS = "THREATS_FOUND"

METRIC_SCAN_CLEAN = "MalwareScanClean"
METRIC_SCAN_THREATS_FOUND = "MalwareScanThreatsFound"
METRIC_SCAN_UNSCANNABLE_BLOCKED = "MalwareScanUnscannableBlocked"
METRIC_SCAN_UNSCANNABLE_ALLOWED = "MalwareScanUnscannableAllowed"
METRIC_SCAN_VERDICT_BEFORE_INGEST = "MalwareScanVerdictBeforeIngest"
METRIC_SCAN_VERDICT_DUPLICATE = "MalwareScanVerdictDuplicate"
METRIC_SCAN_VERDICT_SUPERSEDED = "MalwareScanVerdictSuperseded"
#: A refusing verdict that reached a row which had already left MALWARE_SCANNING
#: without this refusal being recorded. Distinct from
#: ``MalwareScanVerdictDuplicate`` on purpose: a duplicate is routine
#: at-least-once redelivery and needs nobody's attention, whereas this means a
#: document left the gate with no verdict and was processed unscanned. Counting
#: the two together is what made the original bug silent.
METRIC_SCAN_VERDICT_UNAPPLIED_REFUSAL = "MalwareScanVerdictUnappliedRefusal"
METRIC_SCAN_JOB_FINALIZE_FAILED = "MalwareScanJobFinalizeFailed"

#: The #719 stale-output purge failure. Not a malware metric, but it is emitted
#: through the same helper, so it gets a constant for the same reason the others
#: do: an inline literal is invisible to the gate that checks metrics are
#: dashboarded.
METRIC_STALE_OUTPUT_PURGE_FAILED = "StaleOutputPurgeFailed"

#: Published when a document is HELD at the gate (`MalwareScanHeld`), and when
#: any verdict is applied (`MalwareScanVerdictApplied`).
#:
#: These two exist for the one stall nothing else can see. Every other metric
#: here is published when something is *decided*, so the failure where GuardDuty
#: never answers at all — a plan deleted, a GATE_ONLY stack pointed at a plan
#: that does not cover this bucket, GuardDuty disabled in the Region, the plan's
#: role broken — halts ingest completely while every one of them reads zero. On
#: a gate that fails closed that is the loudest possible failure and the
#: quietest signal: uploads arriving with nothing being decided is only visible
#: as the *absence* of the others, and you cannot alarm on an absence without a
#: series to compare it against.
METRIC_SCAN_HELD = "MalwareScanHeld"
METRIC_SCAN_VERDICT_APPLIED = "MalwareScanVerdictApplied"


def object_version_of(event_object: dict) -> str:
    """The discriminator identifying WHICH upload a verdict belongs to.

    S3's ``version-id`` when the event carries one, else the ETag. Derived the
    same way from the ``Object Created`` event (``detail.object``) and from the
    GuardDuty verdict (``detail.s3ObjectDetails``), which is what makes the two
    comparable — the two services spell the same two fields differently
    (``version-id``/``etag`` against ``versionId``/``eTag``), so both spellings
    are accepted on each side rather than assumed per caller.

    The ETag fallback matters because it is the only field guaranteed present,
    and ``"null"`` is specifically excluded from the version-id side on purpose:
    a bucket with versioning *suspended* reports ``version-id="null"`` for every
    object, which would make every upload look like the same version, and
    ``"null"`` is truthy so a plain ``or`` chain would short-circuit on it. The
    ETag is specific to the object's bytes, so falling through to it when the
    version id is ``"null"`` restores discrimination between distinct files.
    This repository's input bucket has versioning Enabled, so the fallback
    should never engage in practice — but a document that cannot be
    discriminated at all would be admitted by any verdict, so there is no safe
    "unknown" value.

    ⚠️ **The value carries its KIND as a prefix** (``v:`` for a version id,
    ``e:`` for an ETag), and that is not cosmetic. The upload path reads this
    from the S3 event and the verdict path from GuardDuty's, and the two are
    independent producers: if one supplies a version id while the other supplies
    only an ETag, both values are non-empty and unequal. Without the prefix that
    is indistinguishable from a genuine same-key re-upload, so the verdict is
    discarded as superseded and the document waits for ever — not as a race, but
    deterministically, for *every* document, with the metric blaming re-uploads,
    which is the one explanation that stops an operator looking. With the prefix
    the caller can see that the two sides are not comparable and fall back to the
    status clause alone, which is what it already does when one side is absent.
    """

    def _real(value):
        value = str(value or "").strip()
        return "" if value in ("", "null") else value

    version = _real(event_object.get("version-id")) or _real(
        event_object.get("versionId")
    )
    if version:
        return f"v:{version}"
    etag = _real(event_object.get("etag")) or _real(event_object.get("eTag"))
    if etag:
        # Quoting differs between producers; S3 wraps an ETag in literal quotes
        # in some surfaces and not others, and that difference alone would read
        # as a different object.
        return f"e:{etag.strip('"')}"
    return ""


def version_kinds_are_comparable(left: str, right: str) -> bool:
    """Whether two discriminators describe the same KIND of identifier.

    Both empty is not comparable either — there is nothing to compare — and the
    caller treats that the same way: drop the version clause rather than pin the
    condition on an equality that can never hold.
    """
    if not left or not right:
        return False
    return left.split(":", 1)[0] == right.split(":", 1)[0]


class ScanVerdictBeforeIngestError(Exception):
    """The verdict arrived before the upload event that creates the document row.

    Raised so the verdict is re-delivered. EventBridge invokes this function
    asynchronously, so a raised error is retried by **Lambda's** asynchronous
    retries — two of them, about one and then about two minutes apart (made
    explicit in the template's ``EventInvokeConfig``), after which the event goes
    to ``QueueSenderDLQ``. The rule target's ``RetryPolicy`` does not apply here:
    it covers only EventBridge's hand-off to Lambda, which succeeds as soon as
    Lambda accepts the event. GuardDuty's scan
    is *triggered by* the same ``Object Created`` event this function consumes, so
    the verdict normally cannot precede it — but EventBridge offers no ordering or
    latency guarantee, and GuardDuty's own ``s3Throttled`` flag exists because
    delays happen. Creating the row here instead would race the upload path into
    overwriting a terminal status with ``MALWARE_SCANNING``, which hangs the
    document for good.

    Also raised when the row EXISTS but still describes an earlier upload of the
    same key — a previous run's terminal state, or a gate still waiting on an
    older version — while the verdict is for the version the bucket holds now.
    That is the same race on a reused key: the upload event for this version has
    not rewritten the row yet. See :func:`_handle_verdict_condition_failure`.
    """


#: S3 error codes meaning the key holds no current object at all (deleted, or a
#: delete marker is current). Not a transient fault: no verdict can describe the
#: current bytes of a key that has none.
_NO_CURRENT_OBJECT_ERROR_CODES = frozenset({"404", "NoSuchKey", "NotFound"})


def current_object_version(bucket: str, object_key: str, kind: str) -> str:
    """The discriminator of the object currently stored at ``bucket/object_key``.

    Returned in the same form :func:`object_version_of` gives an event, and in
    the requested KIND (``"v"`` or ``"e"``), so it compares directly with a
    verdict's discriminator. Building it from only the field of that kind matters:
    a versioned bucket's ``HeadObject`` returns both a version id and an ETag, and
    ``object_version_of`` prefers the version id, so a verdict carrying only an
    ETag would otherwise never compare equal to the current object.

    Returns ``""`` when the key has no current object. Any other failure is
    raised to the caller, which decides what an unanswerable question means.
    """
    try:
        head = s3.head_object(Bucket=bucket, Key=object_key)
    except ClientError as e:
        code = str(e.response.get("Error", {}).get("Code", ""))
        if code in _NO_CURRENT_OBJECT_ERROR_CODES:
            return ""
        raise
    if kind == "v":
        return object_version_of({"versionId": head.get("VersionId")})
    return object_version_of({"eTag": head.get("ETag")})


def _put_metric(name: str, value: float = 1.0) -> None:
    """Emit one count. Fire-and-forget: telemetry must never fail an ingest."""
    try:
        cloudwatch.put_metric_data(
            Namespace=METRIC_NAMESPACE,
            MetricData=[{"MetricName": name, "Value": value, "Unit": "Count"}],
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not emit metric {name}: {e}")


def _is_validation_object(object_key: str) -> bool:
    """True for GuardDuty's permission-probe object.

    Matches the bare key and any prefixed form. The key is documented at the
    bucket root, which is where it lands for a whole-bucket plan, but a plan
    scoped to object prefixes writes it under each prefix — so matching only the
    root form would reintroduce the phantom document for anyone using
    ``ObjectPrefixes`` on a ``GATE_ONLY`` plan.
    """
    return object_key == MALWARE_VALIDATION_OBJECT_KEY or object_key.endswith(
        "/" + MALWARE_VALIDATION_OBJECT_KEY
    )


def _is_workflow_intake(object_key: str) -> bool:
    """True for an object a workflow trigger takes: under the intake root, compared as
    the literal key, which is what the trigger's EventBridge rule matches."""
    return bool(WORKFLOW_INTAKE_PREFIX) and object_key.startswith(
        WORKFLOW_INTAKE_PREFIX
    )


def _is_workflow_record(object_key: str) -> bool:
    """True for a record a workflow lookup step reads: under the records root, compared
    as the literal key."""
    return bool(WORKFLOW_RECORDS_PREFIX) and object_key.startswith(
        WORKFLOW_RECORDS_PREFIX
    )


def decide_admission(
    scan_status: str, result_status: str, allow_unscannable: bool
) -> "tuple[Status, str]":
    """Map a GuardDuty verdict to the status to store, and a reason code.

    Pure, so the policy can be tested without DynamoDB, SQS or an event.

    **Default-deny on anything unrecognised.** A document is admitted only on the
    exact pair ``scanStatus=COMPLETED`` and ``scanResultStatus=NO_THREATS_FOUND``.
    An empty result, a value GuardDuty adds in future, and a malformed event all
    fall through to the unscannable branch. The alternative — treating "not
    THREATS_FOUND" as clean — turns every future API addition and every parse slip
    into an open gate. Requiring ``COMPLETED`` as well as the clean result is
    belt-and-braces: the two fields are documented to agree, so a payload where
    they do not is one this code does not understand.
    """
    if scan_status == SCAN_STATUS_COMPLETED and result_status == SCAN_RESULT_CLEAN:
        return Status.QUEUED, "clean"
    if result_status == SCAN_RESULT_THREATS:
        return Status.QUARANTINED, "threats_found"
    if allow_unscannable:
        return Status.QUEUED, "unscannable_allowed"
    return Status.MALWARE_SCAN_FAILED, "unscannable_blocked"


#: The policy when the configuration cannot be read, or names none. Fails closed
#: on the admission question: an unreadable policy is not a permissive one.
#: Alerting defaults ON for the same reason — the safe failure for a notification
#: is an extra message, not a missing one.
_DEFAULT_MALWARE_POLICY = {"allow_unscannable": False, "alert_on_block": True}


def malware_policy_for(config_version=None, config_revision=None) -> "dict":
    """Read the ``malware_scanning`` policy for one document's configuration.

    Read from the document's own Configuration Profile, so the policy applied to
    a document is the one in the configuration version pinned at upload rather
    than whatever is active when the verdict happens to land — which may be
    minutes later and, for a batch, a different version for every file.

    ``allow_unscannable`` needs TWO yeses: the config value and the
    ``AllowUnscannableDocuments`` stack parameter. The config is editable by any
    Admin from the web UI, and a posture that one UI edit can lower is not much
    of a posture — so the stack parameter is a ceiling, not a default.
    """
    policy = dict(_DEFAULT_MALWARE_POLICY)
    try:
        from idp_common.config import get_config

        config = get_config(
            table_name=CONFIG_TABLE or None,
            version=config_version,
            revision=config_revision,
        )
        section = (config or {}).get("malware_scanning") or {}
    except Exception as e:  # noqa: BLE001
        logger.warning(
            f"Could not read the malware_scanning policy ({e}); falling back to "
            f"{policy} — unscannable documents stay blocked"
        )
        return policy

    configured_allow = (
        str(section.get("on_unscannable", "block")).strip().lower() == "allow"
    )
    policy["allow_unscannable"] = configured_allow and ALLOW_UNSCANNABLE_CEILING
    if configured_allow and not ALLOW_UNSCANNABLE_CEILING:
        logger.info(
            "Configuration asks to allow unscannable documents, but the "
            "AllowUnscannableDocuments stack parameter is false; blocking"
        )
    # Explicit `is not False` rather than truthiness: the schema default is true,
    # so only a deliberate `false` turns alerting off, and an absent key must not.
    policy["alert_on_block"] = section.get("alert_on_block", True) is not False
    return policy


def _publish_alert(subject: str, message: str) -> None:
    """Publish an operator alert, if a topic is configured.

    Best-effort by design: the document's status is already persisted before this
    runs, so a failure here loses a notification, not a decision. Raising would
    re-deliver the verdict, and the re-delivery takes the duplicate path, which
    would not re-publish anyway.
    """
    if not ALERTS_TOPIC_ARN:
        logger.warning("No ALERTS_TOPIC_ARN configured; not publishing: %s", subject)
        return
    try:
        sns.publish(TopicArn=ALERTS_TOPIC_ARN, Subject=subject[:100], Message=message)
    except Exception as e:  # noqa: BLE001
        logger.error(f"Failed to publish malware alert: {e}")


# Built once per container, not once per document. This runs on the hottest
# ingest path there is, and the clients above (sqs/s3/cloudwatch) are already
# module-scope for the same reason: a fresh boto3 resource per invocation discards
# the connection pool and re-reads the credential chain. Memoized on the table
# name rather than built at import, because the environment variable is read at
# call time and an unset one must degrade rather than raise at cold start.
_CONFIG_CLIENTS: dict = {}


def _config_table(table_name):
    key = ("table", table_name)
    if key not in _CONFIG_CLIENTS:
        _CONFIG_CLIENTS[key] = boto3.resource("dynamodb").Table(table_name)
    return _CONFIG_CLIENTS[key]


def _config_manager(table_name):
    key = ("manager", table_name)
    if key not in _CONFIG_CLIENTS:
        _CONFIG_CLIENTS[key] = ConfigurationManager(table_name=table_name)
    return _CONFIG_CLIENTS[key]


def _indexed_attribute_keys():
    """The stack's indexed attribute keys (#1851); empty when none are configured.

    Fails open to "none": a read fault must not stop intake. The document then gets
    no lookup items until a reprocess or a backfill re-syncs it, and a lookup never
    returns a wrong answer from a stale item, because it re-checks every hit
    against the document's stored attributes.
    """
    config_table_name = os.environ.get("CONFIG_TABLE")
    if not config_table_name:
        return []
    try:
        return IndexedKeysStore(_config_table(config_table_name)).get()
    except Exception as e:  # noqa: BLE001 - see docstring
        logger.error("Could not read the indexed attribute keys (%s)", type(e).__name__)
        _emit("AttributeIndexSettingsLookupFailed")
        return []


def _lookup_sync_failed():
    """Count a document whose attribute lookup items could not be written (#1851).

    The document still processes; it is missing from attribute lookups until a
    reprocess or a backfill re-syncs it, and this metric is what says so.
    """
    _emit("AttributeLookupSyncFailed")


def _emit(metric_name, dimensions=None):
    """Fire-and-forget telemetry. Never let an emit affect document ingest.

    Same shape as the ``StaleOutputPurgeFailed`` emit below: wrapped in its own
    try/except, because a CloudWatch hiccup must not turn into a dropped document.
    """
    try:
        datum = {"MetricName": metric_name, "Value": 1, "Unit": "Count"}
        if dimensions:
            # Truncated to CloudWatch's 255-character dimension-value limit. A
            # mapping prefix may be up to 512 bytes -- `_MAX_PREFIX_LEN`, refused
            # above that at validation time -- so an untruncated value can exceed
            # the limit and make put_metric_data raise InvalidParameterValue, which
            # the bare `except` below would swallow, losing the metric silently for
            # exactly the long-prefix deployments most likely to need it.
            datum["Dimensions"] = [
                {"Name": name, "Value": str(value)[:255]}
                for name, value in dimensions.items()
            ]
        cloudwatch.put_metric_data(Namespace=METRIC_NAMESPACE, MetricData=[datum])
    except Exception:
        pass  # telemetry must not affect document ingest


#: The processing issue recorded on a document whose prefix-mapping lookup failed at
#: ingest (#597). The lookup still fails OPEN -- see `resolve_configuration` -- and
#: this is what makes that visible on the document itself rather than only on a
#: metric an operator has to correlate with it.
ISSUE_PREFIX_MAPPING_LOOKUP_FAILED = "config_prefix_mapping_lookup_failed"


def _record_lookup_failure(document, root_cause):
    """Flag ``document`` as having been routed with no prefix mapping consulted.

    ``root_cause`` is the exception's *type* (and AWS error code), never its
    message: the issue is shown to anyone who can see the document, and an AWS
    error message can carry a role ARN and so an account id.

    Not recorded for one of this deployment's own producers: mappings never apply
    to those, so "no mapping was applied, reprocess to apply it" would be false.
    """
    if is_internal_producer(document.submission_source):
        return
    document.processing_issues.append(
        ProcessingIssue(
            stage="ingest",
            severity="warning",
            code=ISSUE_PREFIX_MAPPING_LOOKUP_FAILED,
            message=(
                "The configuration prefix mappings could not be read when this "
                "document arrived, so no mapping was applied to it. It was "
                "processed under the profile its upload named, or the active "
                "profile if it named none. Reprocess it once the mappings are "
                "readable to apply the mapping for its folder."
            ),
            root_cause=root_cause,
        )
    )


def _error_kind(error):
    """``ClientError: <Code>`` for an AWS error, else the exception's type name."""
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code") or "Unknown"
        return f"ClientError: {code}"
    return type(error).__name__


def resolve_configuration(document, object_key):
    """Decide the Configuration Profile and revision for one incoming document.

    This replaced an ``if not document.config_version:`` fallback that only filled in
    the active profile when the object carried no metadata. A prefix mapping in the
    default ``mapping`` conflict mode has to be able to *overwrite* a value
    ``Document.from_s3_event`` already read, so there is now one resolution order in
    one place rather than two that have to be kept consistent.

    No caller identity is available here — this is an EventBridge S3 event, so there
    is nobody to scope. The scope check for a caller-chosen destination lives in the
    upload resolver, where the caller exists; see
    ``nested/api-resolvers/src/lambda/upload_resolver/index.py``.

    Returns the ``ConfigAssignment``. A ``rejected`` assignment means the caller must
    record the document as FAILED and not enqueue it.
    """
    config_table_name = os.environ.get("CONFIG_TABLE")
    if not config_table_name:
        # Alarmed, not just logged, on the same grounds the upload resolver uses for
        # the same condition: the variable is wired unconditionally by the template,
        # so reaching this means the deployment is misconfigured, and the window it
        # opens is the one `PrefixMappingLookupFailed` is alarmed for -- every
        # 'Refuse the conflict' mapping bypassed and every mapped prefix treated as
        # unmapped. Here it opens for EVERY document rather than for one upload,
        # which makes this the path where invisibility costs most. Failing open is
        # still right and is argued in the resolver's docstring; what was wrong was
        # that the same justification had been written twice and acted on once.
        logger.error(
            "CONFIG_TABLE is not set; processing %s under the default "
            "configuration, with every prefix mapping bypassed",
            object_key,
        )
        _emit("PrefixMappingLookupFailed")
        _record_lookup_failure(document, "CONFIG_TABLE is not set")
        return None

    table = _config_table(config_table_name)

    mappings = []
    try:
        mappings = PrefixMappingStore(table).list()
    except Exception as e:
        # Fail OPEN, deliberately: falling through to today's behaviour is better
        # than halting ingest for the whole deployment because a routing table could
        # not be read. The cost is that a transient error bypasses every `reject`
        # mapping, which is why this is alarmed rather than only logged. The
        # reasoning is written out in idp_common.config.prefix_mappings.
        logger.error(
            "Could not read the configuration prefix mappings for %s (%s); "
            "falling back to the upload's own configuration",
            object_key,
            e,
        )
        _emit("PrefixMappingLookupFailed")
        _record_lookup_failure(document, _error_kind(e))

    # Attribute mappings (#1851) are read only for a document that has attributes,
    # so one without them costs exactly the reads it always did. Failing open, for
    # the reason the prefix mappings do: the document is then routed as if no
    # attribute mapping existed. It publishes its own metric,
    # `AttributeMappingLookupFailed`, alarmed by AttributeMappingLookupFailedAlarm.
    attribute_mappings = []
    if document.attributes:
        try:
            attribute_mappings = AttributeMappingStore(table).list()
        except Exception as e:  # noqa: BLE001 - see above
            logger.error(
                "Could not read the configuration attribute mappings for %s (%s); "
                "routing it as if there were none",
                object_key,
                type(e).__name__,
            )
            _emit("AttributeMappingLookupFailed")

    manager = _config_manager(config_table_name)

    def profile_exists(profile):
        """Whether a profile head item is there, without reading its body.

        ``ProjectionExpression`` matters on this path: a configuration body is tens
        to hundreds of KB gzipped into the same item, and this question is asked once
        per mapped document.
        """
        item = table.get_item(
            Key={"Configuration": f"Config#{profile}"},
            ProjectionExpression="Configuration",
        ).get("Item")
        return bool(item)

    assignment = resolve_config_assignment(
        object_key,
        metadata_profile=document.config_version,
        metadata_revision=document.config_revision,
        submission_source=document.submission_source,
        mappings=mappings,
        # ⚠️ `manager.resolve_active_version`, NOT this module's
        # `resolve_active_config_version`. The two differ on one state and it is a
        # state every fresh stack is in: with no profile marked active the local
        # function answers `None` and the manager answers `"default"`, which the
        # manager's own docstring calls normal rather than an error. The other three
        # call sites inject the manager, so keeping the local one here made the
        # REFERENCE answer the divergent one -- the upload resolver and the dry run
        # would resolve `default` and scope-check it, while ingest resolved no
        # profile and skipped the guard, so the preview disagreed with what actually
        # happened. It also made `_active`'s claim that the revision is pinned at
        # ingest false on such a stack, since a `None` profile has no revision to
        # resolve. The end state is unchanged either way, because `queue_processor`
        # already backfills an unset version with the same call; what changes is
        # that all four sites now answer one question the same way.
        active_profile=manager.resolve_active_version,
        published_revision=manager.resolve_published_revision,
        profile_exists=profile_exists,
        attributes=document.attributes,
        attribute_mappings=attribute_mappings,
    )

    if document.submission_source and not is_internal_producer(
        document.submission_source
    ):
        # Not refused and not exempted: an unrecognised value is an ordinary upload
        # (#597). Logged because a producer of this repository's own that was added
        # without a matching entry in INTERNAL_SUBMISSION_SOURCES lands here.
        logger.warning(
            "%s carries submission-source %r, which is not one of this "
            "deployment's own producers; prefix mappings apply to it as to any "
            "upload",
            object_key,
            document.submission_source,
        )

    logger.info("Configuration for %s: %s", object_key, assignment.reason)
    if assignment.unresolvable:
        # Refused, since #597, rather than falling through -- but still its own
        # metric, so the alarm that names a stale mapping keeps firing for it and
        # `PrefixMappingRejected` keeps meaning a conflict refusal.
        _emit("PrefixMappingUnresolvable")
        # The marker string stays the same for an attribute mapping, because the
        # alarm sends an operator looking for it; the reason names which kind.
        logger.warning("Stale prefix mapping for %s: %s", object_key, assignment.reason)
    if assignment.rejected:
        if not assignment.unresolvable:
            _emit("PrefixMappingRejected")
        logger.warning("Refusing %s: %s", object_key, assignment.reason)
        return assignment
    if assignment.mapping_prefix:
        _emit("PrefixMappingApplied", {"Prefix": assignment.mapping_prefix})
    if assignment.mapping_attribute:
        # An attribute mapping's claim (#1851) decided the document's profile: no
        # prefix mapping matched, or the one that did defers to the producer. A
        # claim a prefix mapping overrode or agreed with is not counted, unlike
        # `PrefixMappingApplied`, which counts every matched key. The reprocess
        # path publishes it under the same condition. Dimensionless: the value is
        # caller-supplied data.
        _emit("AttributeMappingApplied")
    if assignment.conflict:
        _emit("PrefixMappingConflict", {"Winner": assignment.source})
        logger.warning(
            "Configuration conflict for %s: %s", object_key, assignment.reason
        )

    document.config_version = assignment.profile
    document.config_revision = assignment.revision
    document.config_source = assignment.source
    document.config_mapping_prefix = assignment.mapping_prefix
    return assignment


class TenantIsolationUnavailable(RuntimeError):
    """Strict tenant isolation could not be evaluated for one document.

    Raised OUT of the handler, never caught: this function is invoked
    asynchronously by EventBridge, so Lambda retries the event twice and then sends
    it to ``QueueSenderDLQ``, which is alarmed. The object stays in the Input
    bucket and nothing has been written for it yet, so the recovery is a re-upload
    once the cause is fixed. That is the fail-closed reading: the prefix-mapping
    read fails open because a routing table being unreadable must not halt ingest,
    but under strict isolation an unevaluable boundary is exactly the condition
    the mode exists to refuse.
    """


def _test_run_profile(run_id):
    """The profile a Test Studio run still in progress is defined by, or ``None``.

    ``testrun#<id>`` / ``metadata`` in the TrackingTable is written by the test
    runner when a run starts, under the caller's configuration scope, and nothing an
    uploader controls can create one, which is what makes it evidence for
    ``ingest_rejection_reason``'s Test Studio exemption rather than one more claim.

    Only a run that has not reached a terminal status counts. The copier writes a
    run's documents while the run is in flight; a finished run has nothing more to
    write, so honouring its record afterwards would let anyone who learns a
    historical run id replay it to place a document under that run's profile. A
    record with no status at all is refused too: every writer sets one, so its
    absence is not evidence of anything.
    """
    table_name = os.environ.get("TRACKING_TABLE")
    if not table_name or not run_id:
        return None
    item = (
        _config_table(table_name)
        .get_item(
            Key={"PK": f"testrun#{run_id}", "SK": "metadata"},
            ProjectionExpression="ConfigVersion, #status",
            ExpressionAttributeNames={"#status": "Status"},
            ConsistentRead=True,
        )
        .get("Item")
    ) or {}
    status = item.get("Status")
    if not status or status in RUN_STATUS_TERMINAL:
        return None
    return item.get("ConfigVersion") or None


def enforce_tenant_boundary(document, object_key, assignment):
    """Strict mode: refuse a document whose key and profile belong to different tenants.

    Returns ``assignment`` unchanged when the mode is ``Off`` — with no read of any
    kind, so an ``Off`` stack is on exactly the path it was on before — or when the
    boundary holds. Returns a rejected copy carrying the reason when it does not.
    Raises :class:`TenantIsolationUnavailable` when the check cannot be made.
    """
    if not is_strict_isolation():
        return assignment
    if assignment is None:
        # Configuration resolution failed or CONFIG_TABLE is unset. Off mode
        # continues unpinned; strict mode cannot know which profile the document
        # would run under, so it cannot say the boundary holds.
        raise TenantIsolationUnavailable(
            f"No configuration could be resolved for {object_key}, so its tenant "
            f"boundary cannot be checked"
        )
    if assignment.rejected:
        return assignment
    config_table_name = os.environ.get("CONFIG_TABLE")
    try:
        tenants = TenantStore(_config_table(config_table_name)).list()
    except Exception as e:
        _emit("TenantIsolationLookupFailed")
        raise TenantIsolationUnavailable(
            f"Could not read the tenant declarations for {object_key}: {e}"
        ) from e
    reason = ingest_rejection_reason(
        object_key,
        assignment.profile,
        tenants,
        submission_source=document.submission_source,
        test_run_profile=_test_run_profile,
    )
    if not reason:
        return assignment
    _emit("TenantBoundaryRejected")
    logger.warning("Refusing %s: %s", object_key, reason)
    return dataclasses.replace(
        assignment,
        profile=None,
        revision=None,
        source=SOURCE_REJECTED,
        rejected=True,
        reason=reason,
    )


def _send_to_queue(document, object_key, event_type=EVENT_DOCUMENT_QUEUED):
    """Hand a document to the processing queue, to run from the beginning.

    A new upload, or one the malware gate admitted. The body is the document's
    JSON: a document that has not been processed has no pages or sections to
    store elsewhere.
    """
    logger.info(f"Sending document to SQS queue: {object_key}")
    message_id = send_run(
        sqs,
        queue_url,
        document=document,
        plan=RunPlan(kind=RunKind.NEW_UPLOAD, start="beginning"),
        event_type=event_type,
        working_bucket=None,
    )
    logger.info(f"SQS message id: {message_id}")
    return message_id


#: The output subprefixes a re-upload under an existing key removes before the new
#: document runs: what the previous document left that the new run would read or
#: serve as its own. See ``_purge_stale_outputs``.
REUPLOAD_PURGE_SUBPREFIXES = ("pages/", "summary/")


def _purge_stale_outputs(output_bucket, object_key, input_bucket=None):
    """Remove output left behind by a previous upload of this same key.

    Without this, a re-upload that reuses an existing filename (e.g. replacing
    a W2 with a W3 under `test.pdf`) would let the OCR function's retry-safe
    recovery mechanism (`discover_existing_ocr_pages`) resurrect the previous
    document's OCR results, so classification/extraction would consume text
    from the OLD document and the UI would show stale extraction. Issue #719.

    Scoped to the subprefixes in ``REUPLOAD_PURGE_SUBPREFIXES`` rather than the
    whole of ``<key>/`` (the reprocess resolver keeps the broad purge because its
    "start over" intent is deliberate and the caller is an authenticated admin
    action):

    * ``pages/`` is the only subprefix ``discover_existing_ocr_pages`` reads, so
      purging it closes #719.
    * ``summary/`` holds ``summary.json``, ``summary.md`` and ``fulltext.txt``.
      Summarization writes all three again when it runs, but a run that does not
      summarize (summarization disabled in the new configuration, or failing)
      would leave the previous document's files in place, and the chat
      processor reads ``fulltext.txt`` as its cached copy of the document's text.
      Nothing reads ``summary/`` other than through the tracking row's
      ``SummaryReportUri``, which the new row does not carry, or through that
      cache, which the chat processor rebuilds when it is missing.

    The input bucket is passed so that a document stored beneath this one (an
    upload at ``foo/summary/x.pdf`` or ``foo/pages/x.pdf`` beside one at
    ``foo``) keeps its outputs, which also sit under ``foo/``.

    No-op on a fresh key. Preserves `<key>/runs/` (version-history manifests).

    Known trade-off (concurrent re-uploads mid-flight): if a prior
    workflow for the same key is still writing to ``pages/*`` when a
    NEW upload arrives, this purge deletes pages the running OCR is
    actively writing. The prior workflow keeps writing whatever pages
    come after the purge, so the new workflow's OCR discovery sees a
    partial subset of stale pages and resurrects them — the resulting
    extraction is a mix of old and new document text. This is a
    regression only in the concurrent-race case (previously the new
    workflow saw ALL of the old document's pages and was uniformly
    wrong; now it can be mixed). A full fix needs content-etag-keyed
    OCR recovery (out of scope for #719). For the non-concurrent
    case — which is what #719 actually covers — the purge is correct.

    Runs on the upload event, not on the malware verdict: it is about the
    previous occupant of the key, which the new upload has already replaced.
    """
    try:
        deleted = delete_current_output_objects(
            s3,
            output_bucket,
            object_key,
            subprefixes=REUPLOAD_PURGE_SUBPREFIXES,
            input_bucket=input_bucket or None,
        )
        if deleted:
            logger.info(
                f"Purged {deleted} stale output objects for re-uploaded key "
                f"s3://{output_bucket}/{object_key}/ "
                f"({', '.join(REUPLOAD_PURGE_SUBPREFIXES)})"
            )
    except Exception as e:
        # Non-fatal: OCR will still run but may recover stale partial data,
        # silently reproducing #719. Logged at ERROR AND emitted as a
        # CloudWatch metric so an operator can alarm on it without
        # depending on log-scraping (matches the round-16 pattern in
        # queue_processor._put_drift_sample). The alternative (raise →
        # Lambda's async retries exhaust → QueueSenderDLQ) is worse:
        # customers would rather see a possibly-stale extraction than
        # have the ingest silently disappear. queue_sender is
        # ``Type: CloudWatchEvent`` (EventBridge Object-Created rule),
        # so EventBridge invokes it asynchronously and retries/DLQ behavior
        # is Lambda's async-invoke semantics, not an SQS DLQ on the source.
        logger.error(f"Failed to purge previous output data for {object_key}: {e}")
        _put_metric(METRIC_STALE_OUTPUT_PURGE_FAILED)


# The document history (the tracking table), built on first use: None when neither
# DOCUMENT_HISTORY_TABLE nor TRACKING_TABLE is set, and nothing is recorded.
_HISTORY_STORE_CACHE: dict = {}


def _history_store():
    if "store" not in _HISTORY_STORE_CACHE:
        _HISTORY_STORE_CACHE["store"] = history_store_from_env()
    return _HISTORY_STORE_CACHE["store"]


def _event_ms(event):
    """The upload event's time in epoch ms (stable across redeliveries), or None."""
    try:
        at = datetime.fromisoformat(str(event.get("time")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return int(at.timestamp() * 1000)


def _record_upload(event, object_key, reupload):
    """Record ``uploaded`` (or ``reuploaded`` over an existing row), keyed on the
    object's version (or the event's sequencer) and stamped with the event's
    time, so a redelivered event records once. Best-effort."""
    store = _history_store()
    if store is None:
        return
    detail_object = (event.get("detail") or {}).get("object") or {}
    source_id = object_version_of(detail_object) or detail_object.get("sequencer")
    if not source_id:
        logger.info("event=document_history_skipped reason=no_object_version")
        return
    details = {}
    if detail_object.get("size") is not None:
        details["size"] = detail_object.get("size")
    store.record(
        DocumentHistoryEntry.new(
            object_key,
            "reuploaded" if reupload else "uploaded",
            source="doc",
            source_id=str(source_id),
            details=details,
            now_ms=_event_ms(event),
        )
    )


def _expiry_timestamp():
    return int((datetime.now(timezone.utc) + timedelta(days=retentionDays)).timestamp())


@xray_recorder.capture("queue_sender")  # pyright: ignore[reportCallIssue] - aws-xray-sdk types capture() as the wrapped function, not the decorator factory
def handler(event, context):
    logger.info(f"Processing event: {json.dumps(sanitize_event_for_logging(event))}")

    detail_type = event.get("detail-type") or ""
    if detail_type == GUARDDUTY_SCAN_RESULT_DETAIL_TYPE:
        return handle_scan_result(event)
    if detail_type and detail_type != S3_OBJECT_CREATED_DETAIL_TYPE:
        # Nothing targets this function with anything else, so reaching here means
        # a rule was pointed at it by mistake. Reported and ignored rather than
        # raised: raising would retry forever against an event we will never
        # understand.
        logger.warning(f"Ignoring unexpected detail-type: {detail_type}")
        return {"statusCode": 200, "skipped": "unexpected_detail_type"}
    # No detail-type is treated as an upload: that is the only event this
    # function had for its whole life, and some callers construct the event by
    # hand.
    return handle_object_created(event)


def handle_object_created(event):
    """An upload landed. Record it, and enqueue it unless a scan must clear it."""
    detail = event["detail"]
    object_key = detail["object"]["key"]
    logger.info(f"Processing file: {object_key}")

    # Ignore S3 "folder" pseudo-objects. Creating a folder in the S3 console
    # writes a zero-byte object whose key ends with '/'. These are not real
    # documents, so skip them instead of starting a spurious workflow.
    if object_key.endswith("/"):
        logger.info(f"Skipping folder pseudo-object (key ends with '/'): {object_key}")
        return {"statusCode": 200, "detail": detail, "skipped": "folder_pseudo_object"}

    if _is_validation_object(object_key):
        logger.info(
            f"Skipping GuardDuty malware-protection validation object: {object_key}"
        )
        return {
            "statusCode": 200,
            "detail": detail,
            "skipped": "malware_validation_object",
        }

    # A document-attributes sidecar (`<key>.idp-attributes.json`) is read by the
    # intake of the document that names it, and is not a document itself (#1851).
    if is_sidecar_key(object_key):
        logger.info(f"Skipping document-attributes sidecar: {object_key}")
        return {
            "statusCode": 200,
            "detail": detail,
            "skipped": "document_attributes_sidecar",
        }

    # Workflow intake: a trigger starts a case for it, and the case submits it.
    if _is_workflow_intake(object_key):
        logger.info("Skipping an object under the workflow intake root")
        return {"statusCode": 200, "detail": detail, "skipped": "workflow_intake"}

    # A workflow record: a lookup step reads it as JSON, so it is not a document.
    if _is_workflow_record(object_key):
        logger.info("Skipping an object under the workflow records root")
        return {"statusCode": 200, "detail": detail, "skipped": "workflow_record"}

    # Get output bucket from environment for the document
    output_bucket = os.environ.get("OUTPUT_BUCKET", "")
    if output_bucket == "":
        raise Exception("OUTPUT_BUCKET environment variable not set")

    # Create document object. `from_s3_event` reads the object's `config-version` /
    # `config-revision` / `submission-source` user metadata.
    current_time = datetime.now(timezone.utc).isoformat()
    document = Document.from_s3_event(event, output_bucket)
    document.queued_time = current_time

    # Resolve the configuration BEFORE the purge below. A prefix mapping in `reject`
    # conflict mode refuses the document, and the purge is destructive — doing it
    # first would delete the previous run's OCR output for this key on behalf of a
    # document that is never going to be processed.
    #
    # It also runs before the malware gate's hold, for a second reason: a refused
    # document must not be parked at MALWARE_SCANNING waiting for a verdict that
    # will decide nothing. Config refusal is terminal, and cheap to establish.
    try:
        assignment = resolve_configuration(document, object_key)
    except Exception as e:
        # Fail open for the same reason the lookup does: a configuration-resolution
        # fault must not drop a document. Downstream steps resolve it themselves.
        logger.error(
            "Could not resolve a configuration for %s (%s); continuing unpinned",
            object_key,
            e,
            exc_info=True,
        )
        assignment = None

    # Outside the fail-open block above, deliberately: under strict isolation an
    # unevaluable boundary raises out of the handler (see TenantIsolationUnavailable).
    resolved = assignment
    assignment = enforce_tenant_boundary(document, object_key, assignment)

    # The row is about to be replaced (and, below, earlier outputs purged): the
    # history the previous upload kept only on the row and in its section results
    # is copied into the document history first.
    reupload = carry_before_row_replaced(s3, _history_store(), object_key)

    if assignment is not None and assignment.rejected:
        # Record the refusal so it is visible in the UI, and stop. Deliberately NOT
        # a silent drop: an operator cannot act on a document that never appeared,
        # and the person who uploaded it cannot tell a refusal from a lost file.
        document.status = Status.FAILED
        document.config_assignment_error = assignment.reason
        document.config_source = assignment.source
        document.config_mapping_prefix = assignment.mapping_prefix
        document_service.create_document(
            document,
            expires_after=_expiry_timestamp(),
            indexed_attribute_keys=_indexed_attribute_keys(),
            on_lookup_sync_failure=_lookup_sync_failed,
        )
        _record_upload(event, object_key, reupload)
        logger.warning("Refused %s at ingest: %s", object_key, assignment.reason)
        return {
            "statusCode": 200,
            "detail": detail,
            "document_id": document.id,
            "refused": (
                "tenant_boundary"
                if assignment is not resolved
                else "config_prefix_mapping_unresolvable"
                if assignment.unresolvable
                else "config_prefix_mapping_conflict"
            ),
        }

    _purge_stale_outputs(
        output_bucket, object_key, (detail.get("bucket") or {}).get("name")
    )

    # Held at the gate, or queued immediately when scanning is off. The two
    # branches differ only here and in whether SQS is called below, which is what
    # keeps a DISABLED deployment on exactly the path it was on before.
    document.status = (
        Status.MALWARE_SCANNING if MALWARE_SCANNING_ENABLED else Status.QUEUED
    )
    if MALWARE_SCANNING_ENABLED:
        # Record WHICH upload the gate is now waiting on. A re-upload of the same
        # key overwrites this, so the earlier upload's verdict no longer satisfies
        # the gate's compare-and-set and cannot admit the newer bytes.
        document.malware_scan_version_id = object_version_of(detail.get("object") or {})

    # Capture X-Ray trace ID for error analysis
    current_segment = xray_recorder.current_segment()
    if current_segment:
        document.trace_id = current_segment.trace_id
        xray_recorder.put_annotation("document_id", document.id)
        logger.info(f"X-Ray trace ID captured: {document.trace_id}")

    # Create document in DynamoDB via document service
    logger.info(f"Creating document via document service: {document.input_key}")

    # Create document in document service with TTL
    created_key = document_service.create_document(
        document,
        expires_after=_expiry_timestamp(),
        indexed_attribute_keys=_indexed_attribute_keys(),
        on_lookup_sync_failure=_lookup_sync_failed,
    )
    logger.info(f"Document created with key: {created_key}")
    _record_upload(event, object_key, reupload)

    if MALWARE_SCANNING_ENABLED:
        # Deliberately NOT sent to SQS. The GuardDuty verdict event is what
        # admits this document; until it arrives the document is visible in the
        # UI as MALWARE_SCANNING and no workflow exists for it.
        logger.info(
            f"Holding {object_key} at the malware gate (mode={MALWARE_SCANNING_MODE})"
        )
        _put_metric(METRIC_SCAN_HELD)
        # ⚠️ A ZERO for the counterpart series, published here and nowhere else.
        #
        # `MalwareScanNoVerdictsAlarm` is metric math over held-vs-applied, and
        # `FILL` fills gaps BETWEEN datapoints — it cannot fill a series that has
        # no datapoints at all. The state the alarm exists for is GuardDuty never
        # answering, which is exactly when `MalwareScanVerdictApplied` is never
        # published, so the expression would evaluate over an empty series and the
        # alarm would sit at OK with `TreatMissingData: notBreaching`: silent in
        # the one condition it was built for.
        #
        # Emitting 0 whenever a document is held makes the series exist as soon as
        # there is anything to be held up, which is the precondition for the
        # comparison to mean anything. It does not disturb the arithmetic — the
        # alarm tests `applied < 1`, and a zero datapoint satisfies that just as a
        # gap was meant to.
        _put_metric(METRIC_SCAN_VERDICT_APPLIED, value=0.0)
        return {
            "statusCode": 200,
            "detail": detail,
            "document_id": document.id,
            "held_for_malware_scan": True,
        }

    _send_to_queue(document, object_key)
    return {"statusCode": 200, "detail": detail, "document_id": document.id}


def handle_scan_result(event, *, _rewrite_retries_left: int = 1):
    """A GuardDuty verdict arrived. Admit the document, or refuse it.

    ``_rewrite_retries_left`` bounds the one internal re-run
    :func:`_handle_verdict_condition_failure` makes when the upload event
    rewrites the row between a failed compare-and-set and the re-read. It is not
    part of the event contract; callers leave it at the default.
    """
    detail = event.get("detail") or {}
    object_details = detail.get("s3ObjectDetails") or {}
    bucket = object_details.get("bucketName") or ""
    object_key = object_details.get("objectKey") or ""

    if not bucket or not object_key:
        logger.error("Scan result carries no s3ObjectDetails bucket/key; ignoring")
        return {"statusCode": 200, "skipped": "malformed_scan_result"}

    if INPUT_BUCKET and bucket != INPUT_BUCKET:
        # The rule filters on the input bucket, so this is defence in depth
        # against a hand-made event or a second plan in the same account.
        logger.info(f"Scan result for another bucket ({bucket}); ignoring")
        return {"statusCode": 200, "skipped": "other_bucket"}

    if _is_validation_object(object_key):
        logger.info("Scan result for the GuardDuty validation object; ignoring")
        return {"statusCode": 200, "skipped": "malware_validation_object"}

    if is_sidecar_key(object_key):
        # The plan scans the whole input bucket, so a sidecar gets a verdict too.
        # It has no tracking row (the upload path skipped it), and treating its
        # verdict as one for a document would raise ScanVerdictBeforeIngestError
        # on every retry and feed the verdicts-not-applied alarm. It is only ever
        # parsed as JSON by the intake of the document that names it.
        logger.info("Scan result for a document-attributes sidecar; ignoring")
        return {"statusCode": 200, "skipped": "document_attributes_sidecar"}

    if _is_workflow_intake(object_key):
        # Not a document here (the upload path skipped it), so no row exists for the
        # verdict; the case's copy under workflows/ gets its own scan and verdict.
        logger.info(
            "Scan result for an object under the workflow intake root; ignoring"
        )
        return {"statusCode": 200, "skipped": "workflow_intake"}

    if _is_workflow_record(object_key):
        # Not a document (the upload path skipped it), so no row exists for the
        # verdict.
        logger.info(
            "Scan result for an object under the workflow records root; ignoring"
        )
        return {"statusCode": 200, "skipped": "workflow_record"}

    if not MALWARE_SCANNING_ENABLED:
        # Reachable if a stack was switched to DISABLED while a verdict was in
        # flight, or if an externally managed plan still points here. Admitting
        # on the strength of it would be acting on a gate this stack no longer
        # claims to run.
        logger.warning(
            "Received a malware verdict while MalwareScanning is DISABLED; ignoring"
        )
        return {"statusCode": 200, "skipped": "scanning_disabled"}

    scan_status = detail.get("scanStatus") or ""
    result_details = detail.get("scanResultDetails") or {}
    result_status = result_details.get("scanResultStatus") or ""
    threats = result_details.get("threats") or []
    # GuardDuty reports the FIRST detected threat only and then marks the scan
    # COMPLETED, so there is never more than one to record.
    threat_name = None
    if threats and isinstance(threats[0], dict):
        threat_name = threats[0].get("name")
    reasons = [str(r) for r in (result_details.get("statusReasons") or [])]
    verdict_time = event.get("time") or datetime.now(timezone.utc).isoformat()
    verdict_version = object_version_of(object_details)

    output_bucket = os.environ.get("OUTPUT_BUCKET", "")
    if output_bucket == "":
        raise Exception("OUTPUT_BUCKET environment variable not set")

    # The document handed to the pipeline must be the one the un-gated path would
    # have handed it. Neither source alone can produce that, and the invariant is
    # worth stating because the two slips are not obvious:
    #
    #   * The TRACKING ROW does not persist the buckets, the config version or
    #     the forced class. `_document_to_create_item` writes the key, the
    #     status, the timestamps, the submission source and the test-set id, and
    #     nothing else. A row-loaded document therefore carries
    #     `input_bucket=None`, so OCR reads `s3://None/<key>` and fails the
    #     document — and `config_version=None`, so a document uploaded with a
    #     pinned configuration silently processes under the active one instead.
    #   * The VERDICT EVENT has no upload timestamp. Rebuilding from it alone
    #     sets `initial_event_time` to the verdict time, so the document list's
    #     "Submitted" column and every duration from it read minutes late, and
    #     the X-Ray trace id the upload captured is lost.
    #
    # So: build the document exactly as the upload path does — same loader, same
    # S3 metadata read, same configuration resolution — and then overlay the few
    # things only the row knows.
    document = Document.from_s3_event(
        {
            "detail": {"bucket": {"name": bucket}, "object": {"key": object_key}},
            "time": verdict_time,
        },
        output_bucket,
        # The attributes were snapshotted at upload and are on the row; re-reading
        # them here would let a sidecar edited during the scan change them.
        read_attributes=False,
    )
    # Same resolver the upload path uses, so a prefix-mapped profile survives the
    # gate. The upload path already refused a rejected document as FAILED before
    # the gate could hold it, so a rejection reaching this point means the mapping
    # (or the profile it names) changed while the scan was in flight. It is acted
    # on below only when the verdict would ADMIT the document: a quarantine or a
    # scan failure is the stronger statement about this file and is not
    # overwritten with a routing complaint, but admitting a rejected document
    # would process it unpinned -- under the active profile -- which is the
    # fall-through #597 removed.
    try:
        assignment = resolve_configuration(document, object_key)
    except Exception as e:  # noqa: BLE001
        # Fail open, matching the upload path: a configuration-resolution fault
        # must not strand a document that already has a verdict.
        logger.error(
            "Could not resolve a configuration for %s (%s); continuing unpinned",
            object_key,
            e,
            exc_info=True,
        )
        assignment = None
    existing = document_service.get_document(object_key)
    if existing is None:
        # The verdict beat the upload event. Handled the same way as a lost
        # compare-and-set below, and for the same reason: creating the row here
        # would race the upload path into overwriting a terminal status with
        # MALWARE_SCANNING, which hangs the document for good.
        _put_metric(METRIC_SCAN_VERDICT_BEFORE_INGEST)
        raise ScanVerdictBeforeIngestError(
            f"Malware verdict for {object_key} arrived before its document row "
            f"existed; raising so Lambda's asynchronous retry re-delivers it"
        )
    # `or` rather than unconditional assignment: the row is authoritative for
    # these, but a row written by an older release may not carry them, and a
    # None would be worse than the verdict-derived value.
    document.initial_event_time = (
        existing.initial_event_time or document.initial_event_time
    )
    document.queued_time = existing.queued_time or document.queued_time
    document.trace_id = existing.trace_id or document.trace_id
    document.submission_source = (
        existing.submission_source or document.submission_source
    )
    document.test_set_id = existing.test_set_id or document.test_set_id
    # The intake snapshot of the caller's attributes, and the warning recorded if
    # intake dropped any, both come from the row: the verdict pass does not read
    # them (`read_attributes=False` above).
    document.attributes = dict(existing.attributes)
    document.processing_issues.extend(
        issue
        for issue in existing.processing_issues
        if issue.code == ISSUE_ATTRIBUTES_DROPPED
    )

    # Strict isolation re-checks the tenant boundary here, because the
    # configuration was just re-resolved: a tenant or mapping change while the scan
    # was in flight could otherwise admit a document the upload path would have
    # refused. Unlike a mapping rejection (see above) this one is acted on, since
    # admitting it would place the document in another tenant's view. Raises, so
    # the verdict is re-delivered, when the boundary cannot be evaluated.
    #
    # It runs AFTER the row overlay above on purpose. `submission_source` decides
    # the internal-producer and Test Studio branches of the rule, and the copy read
    # from object metadata is lost whenever that read fails, while the row's is
    # authoritative -- checking first would refuse a legitimate internal document.
    boundary = enforce_tenant_boundary(document, object_key, assignment)
    tenant_refusal = (
        boundary.reason
        if boundary is not None and boundary is not assignment and boundary.rejected
        else None
    )

    document.malware_scan_status = scan_status
    document.malware_scan_result = result_status
    document.malware_scan_threat = threat_name
    document.malware_scan_reasons = reasons
    document.malware_scan_time = verdict_time

    policy = malware_policy_for(
        config_version=document.config_version,
        config_revision=document.config_revision,
    )
    new_status, reason = decide_admission(
        scan_status, result_status, policy["allow_unscannable"]
    )
    config_refusal = (
        assignment.reason if assignment is not None and assignment.rejected else None
    )
    if tenant_refusal and new_status == Status.QUEUED:
        new_status = Status.FAILED
        reason = "tenant boundary"
        document.config_assignment_error = tenant_refusal
        document.config_source = SOURCE_REJECTED
    elif config_refusal and new_status == Status.QUEUED:
        new_status = Status.FAILED
        reason = "configuration prefix mapping"
        document.config_assignment_error = config_refusal
        document.config_source = SOURCE_REJECTED
    document.status = new_status
    logger.info(
        "Malware verdict for %s: scanStatus=%s result=%s threat=%s reasons=%s "
        "-> %s (%s)",
        object_key,
        scan_status,
        result_status,
        threat_name,
        reasons,
        new_status.value,
        reason,
    )

    # One conditional write lands the verdict and the new status together.
    # Conditional because GuardDuty delivers scan results AT LEAST ONCE: an
    # unconditional write would let a duplicate verdict enqueue the same document
    # a second time. Atomic because two writes would leave a window in which the
    # UI shows QUARANTINED with no threat name to display.
    extra_attributes = {
        "MalwareScanStatus": scan_status,
        "MalwareScanResult": result_status,
        "MalwareScanTime": verdict_time,
        ":scanning": Status.MALWARE_SCANNING.value,
    }
    if threat_name:
        extra_attributes["MalwareScanThreat"] = threat_name
    if new_status == Status.FAILED and document.config_assignment_error:
        # Written with the verdict, in the same conditional update, so the
        # document shows why it was refused the way an upload-time refusal does.
        extra_attributes["ConfigAssignmentError"] = document.config_assignment_error
        extra_attributes["ConfigSource"] = SOURCE_REJECTED
    if reasons:
        extra_attributes["MalwareScanReasons"] = reasons
    # The configuration was re-resolved above, so the ingest-time record of how it
    # was resolved is replaced by this one, in the same conditional write: the
    # document is admitted under THIS resolution, and an upload-time lookup failure
    # that this pass did not repeat must not stay on the row describing it.
    extra_attributes["ProcessingIssues"] = serialize_issue_list(
        document.processing_issues
    )
    extra_attributes["ProcessingIssueCount"] = len(document.processing_issues)

    # The version clause is what stops a clean verdict for one upload admitting a
    # different one: re-uploading the same key while a scan is in flight gives
    # both uploads one document row, so on the status clause alone v1's clean
    # verdict would admit an unscanned v2 — and v2's own verdict would then be
    # discarded as a duplicate. A superseded verdict now fails the condition and
    # the document keeps waiting for the verdict that belongs to the bytes
    # actually in the bucket.
    #
    # ⚠️ Only added when BOTH sides have a discriminator, which is the usual
    # case here (the input bucket has versioning Enabled, and the ETag fallback
    # covers an object a plan reports without a version id). If either is empty,
    # pinning the condition on empty-equals-empty would be unsatisfiable — the
    # service only writes `MalwareScanVersionId` under a truthiness guard, so
    # the stored value is absent, the compare-and-set never holds, the handler
    # takes the "stored equals verdict" duplicate path and silently drops the
    # verdict. The document would then sit at MALWARE_SCANNING until the
    # no-verdicts alarm fired an hour later. Reaching this needs a
    # versioning-disabled bucket AND a missing ETag, which should not happen,
    # but a silent hour-long stall reported as a 200 is the wrong shape of
    # failure to leave on the floor.
    condition = "attribute_exists(PK) AND #ObjectStatus = :scanning"
    stored_version = (existing.malware_scan_version_id or "") if existing else ""
    if version_kinds_are_comparable(verdict_version, stored_version):
        condition += " AND #MalwareScanVersionId = :verdict_version"
        extra_attributes[":verdict_version"] = verdict_version
        # SET as well as compared: an expression attribute NAME has to be
        # registered by something, and the SET clause is what registers it. The
        # write is a no-op by construction when the condition holds.
        extra_attributes["MalwareScanVersionId"] = verdict_version
    elif verdict_version or stored_version:
        # One side has a discriminator and the other does not, which drops the
        # re-upload guard for this verdict. Three conditions produce it, none of
        # them reachable on a stack deployed from this template unmodified:
        #
        #   * The bucket has versioning Suspended, so `version-id` is the literal
        #     "null" (excluded by `object_version_of`) AND the event carried no
        #     ETag either. This template sets `VersioningConfiguration: Enabled`
        #     on the input bucket, so it needs that to have been changed.
        #   * GATE_ONLY against an externally managed plan whose events omit both
        #     `versionId` and `eTag` from `s3ObjectDetails`.
        #   * A KIND mismatch — a version id on one side and an ETag on the other.
        #     `object_version_of` prefixes the kind precisely so this lands here
        #     rather than in the superseded branch below, where it would be read
        #     as a same-key re-upload and strand every document in the deployment
        #     while the metric blamed users for replacing files.
        #
        # Reported rather than refused, because refusing would strand the
        # document at MALWARE_SCANNING with no verdict ever applicable, which is
        # worse than admitting it with the weaker check. Falling back to the
        # status clause alone preserves the at-least-once guard the condition
        # mainly exists for, and the "stored equals verdict" compare in
        # `_handle_verdict_condition_failure` still routes a true duplicate to
        # the duplicate path.
        logger.warning(
            "Verdict version mismatch for %s: event=%r stored=%r — falling back "
            "to the status clause alone. If this is sustained, something upstream "
            "is not supplying the object version.",
            object_key,
            verdict_version,
            stored_version,
        )

    try:
        document_service.update_document_status(
            document.input_key,
            new_status,
            condition_expression=condition,
            extra_attributes=extra_attributes,
        )
    except Exception as e:  # noqa: BLE001
        if getattr(e, "error_code", "") != "ConditionalCheckFailedException":
            raise
        return _handle_verdict_condition_failure(
            document,
            bucket,
            object_key,
            new_status,
            reason,
            verdict_version,
            event=event,
            rewrite_retries_left=_rewrite_retries_left,
            alert_on_block=policy["alert_on_block"],
        )

    if new_status == Status.QUEUED:
        try:
            _send_to_queue(document, object_key)
        except Exception:
            # Put the document back at the gate before re-raising, so the
            # retried delivery finds the condition true and can enqueue it.
            # Without this the status is already QUEUED, the retry takes the
            # duplicate path, and the document sits in QUEUED with no workflow
            # and no SQS message — the silent-stall shape this whole function
            # exists to avoid.
            #
            # ⚠️ The revert is CONDITIONAL on the row still being the admission
            # this invocation wrote (status QUEUED, scan time this verdict's).
            # If the send actually reached SQS and only the response was lost,
            # a retry re-admits and sends a second message; an unconditional
            # revert would then re-open the gate with a message already in
            # flight, so the admission would be delivered twice with the row
            # back in a pre-admission state. Letting the condition fail is the
            # safer answer: nobody else moved the row, so the retry's own
            # compare-and-set will find it where it was left and proceed.
            logger.error(
                "SQS send failed after admitting %s; reverting to MALWARE_SCANNING",
                object_key,
            )
            try:
                document_service.update_document_status(
                    document.input_key,
                    Status.MALWARE_SCANNING,
                    condition_expression=(
                        "#ObjectStatus = :queued AND #MalwareScanTime = :verdict_time"
                    ),
                    extra_attributes={
                        ":queued": Status.QUEUED.value,
                        ":verdict_time": verdict_time,
                        # SET as well as compared, for the same reason as
                        # MalwareScanVersionId on the admission above: an
                        # expression attribute NAME is only registered by a SET
                        # clause, and `update_document_status` registers
                        # `#<Name>` solely for extra_attributes keys that do not
                        # begin with ':'. Without this line `#MalwareScanTime`
                        # reaches DynamoDB undefined and the call raises
                        # ValidationException on EVERY execution — which the
                        # except below logs rather than raises, so the row would
                        # stay QUEUED with nothing in the queue and no way back:
                        # the retried verdict's own condition wants
                        # ObjectStatus=MALWARE_SCANNING and would read the row as
                        # a duplicate. The write is a no-op by construction,
                        # since the condition only holds when the stored value
                        # already equals this one.
                        "MalwareScanTime": verdict_time,
                    },
                )
            except Exception as revert_error:  # noqa: BLE001
                # A condition failure here is the "actually succeeded" case:
                # another delivery (or the SQS message's own workflow) already
                # moved the row. Logged but not re-raised, because we are about
                # to re-raise the original send error for Lambda's async retry.
                code = getattr(revert_error, "error_code", "")
                if code == "ConditionalCheckFailedException":
                    logger.warning(
                        "Not reverting %s: the row is no longer the admission "
                        "this invocation wrote (the SQS send may have reached "
                        "the service despite the error).",
                        object_key,
                    )
                else:
                    logger.error(
                        "Could not revert %s to MALWARE_SCANNING: %s",
                        object_key,
                        revert_error,
                    )
            raise
        _put_metric(METRIC_SCAN_VERDICT_APPLIED)
        _put_metric(
            METRIC_SCAN_UNSCANNABLE_ALLOWED
            if reason == "unscannable_allowed"
            else METRIC_SCAN_CLEAN
        )
        if reason == "unscannable_allowed" and policy["alert_on_block"]:
            # Admitted under an explicit policy, and still worth saying out loud:
            # an unscanned document went into the pipeline.
            _publish_alert(
                f"IDP: unscannable document admitted ({object_key})",
                _refusal_message(document, bucket, object_key, admitted=True),
            )
        return {
            "statusCode": 200,
            "document_id": document.id,
            "malware_verdict": reason,
            "queued": True,
        }

    _handle_refusal(
        document, bucket, object_key, reason, alert=policy["alert_on_block"]
    )
    return {
        "statusCode": 200,
        "document_id": document.id,
        "malware_verdict": reason,
        "queued": False,
    }


def _verdict_attributes(document):
    """The verdict attributes to persist, read off the document.

    Only the attributes — no ``:``-prefixed condition values — because the one
    caller writes unconditionally. Omits an unset field rather than writing an
    empty one, matching the conditional path above.
    """
    attributes = {
        "MalwareScanStatus": document.malware_scan_status,
        "MalwareScanResult": document.malware_scan_result,
        "MalwareScanTime": document.malware_scan_time,
    }
    if document.malware_scan_threat:
        attributes["MalwareScanThreat"] = document.malware_scan_threat
    if document.malware_scan_reasons:
        attributes["MalwareScanReasons"] = document.malware_scan_reasons
    return {k: v for k, v in attributes.items() if v}


def _handle_verdict_condition_failure(
    document,
    bucket,
    object_key,
    new_status,
    reason,
    verdict_version,
    *,
    event,
    rewrite_retries_left,
    alert_on_block=True,
):
    """The compare-and-set lost. Work out why: each cause needs its own response.

    No row yet, or a row still describing an earlier upload while the verdict is
    for the object the bucket holds now: retried. A verdict for an object the key
    no longer holds: discarded as superseded. A row back at MALWARE_SCANNING for
    this verdict's upload by the time it is re-read: the upload event rewrote it
    after the compare-and-set ran, so the verdict is handled again from the top.
    A row aborted while it waited at the gate: the abort stands against a clean
    verdict and a refusal is still applied. A row that has left the gate for
    this same upload otherwise: a duplicate, or a refusal that must still be
    applied. Collapsing any of these would either drop a verdict that should be
    retried or re-apply one that should be ignored.
    """
    existing = None
    try:
        existing = document_service.get_document(document.input_key)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not re-read {object_key} after a failed condition: {e}")

    if existing is None:
        _put_metric(METRIC_SCAN_VERDICT_BEFORE_INGEST)
        raise ScanVerdictBeforeIngestError(
            f"Malware verdict for {object_key} arrived before its document row "
            f"existed; raising so Lambda's asynchronous retry re-delivers it"
        )

    current = getattr(existing.status, "value", existing.status)
    stored_version = existing.malware_scan_version_id or ""

    # A VERSION MISMATCH: the row describes a different upload of this key than
    # the verdict does. That alone does not say which of the two is stale, and
    # assuming the verdict is would be wrong on a reused key: the verdict for a
    # NEW upload can arrive before that upload's own Object Created event has
    # rewritten the row, so the row still holds the previous run's terminal state,
    # or a gate still waiting on an older version. Discarding the verdict then
    # strands the document, because once the upload event lands and parks the row
    # at MALWARE_SCANNING for the new version, no further verdict for it is coming.
    #
    # So the bucket is asked which version is current, and that decides it:
    #
    #   * verdict == current: the ROW is stale. Raise, so the verdict is
    #     re-delivered once the upload event has caught up, exactly as when no
    #     row exists at all. This holds whatever status the stale row is in.
    #   * verdict != current: the verdict is genuinely superseded — it describes
    #     bytes the key no longer holds — and is discarded. This covers a
    #     terminal row too: a refusal for bytes that neither the row nor the
    #     bucket holds has nothing to refuse, and a clean one nothing to admit.
    #
    # Only reached when the two discriminators are comparable and differ, so the
    # true at-least-once duplicate (same version, already applied) and the
    # kind-mismatch fallback both keep the paths below.
    if (
        version_kinds_are_comparable(verdict_version, stored_version)
        and stored_version != verdict_version
    ):
        try:
            current_version = current_object_version(
                bucket, object_key, verdict_version.split(":", 1)[0]
            )
        except Exception:
            # ⚠️ Raised, not discarded. If the bucket cannot be asked, this
            # verdict may be the only one the current upload will ever get, and
            # dropping it is the permanent-stall shape this branch exists to
            # remove; a re-delivery costs one more invocation. The
            # opposite failure — re-delivering a verdict that really was
            # superseded — is bounded by the retry budget and ends in the
            # verdict dead-letter path, which is visible.
            logger.error(
                "Could not read the current version of %s to decide whether its "
                "malware verdict (version %r, row holds %r) is current; raising "
                "so it is re-delivered rather than dropped",
                object_key,
                verdict_version,
                stored_version,
                exc_info=True,
            )
            raise
        if current_version == verdict_version:
            logger.warning(
                "Malware verdict for %s describes the current version %r, but the "
                "row still holds version %r (status %s): the upload event for "
                "this version has not landed yet. Raising so it is re-delivered.",
                object_key,
                verdict_version,
                stored_version,
                current,
            )
            _put_metric(METRIC_SCAN_VERDICT_BEFORE_INGEST)
            raise ScanVerdictBeforeIngestError(
                f"Malware verdict for {object_key} (version {verdict_version!r}) "
                f"arrived before its upload event rewrote the document row, which "
                f"still holds version {stored_version!r}; relying on re-delivery"
            )
        # SUPERSEDED: dropped deliberately — this verdict describes bytes that
        # are no longer in the bucket, and applying it would admit or refuse the
        # wrong ones. The document keeps waiting for the verdict belonging to the
        # version actually stored, and the unapplied-verdict alarm covers the
        # case where that never arrives.
        logger.warning(
            "Superseded malware verdict for %s: it describes version %r but the "
            "key now holds version %r and the document row version %r (status "
            "%s; the key was re-uploaded). Discarding it; the newer upload's own "
            "verdict decides.",
            object_key,
            verdict_version,
            current_version or "<none>",
            stored_version,
            current,
        )
        _put_metric(METRIC_SCAN_VERDICT_SUPERSEDED)
        return {
            "statusCode": 200,
            "document_id": document.id,
            "malware_verdict": reason,
            "superseded": True,
        }

    # REWRITTEN AFTER THE COMPARE-AND-SET: the row is at MALWARE_SCANNING and,
    # having got past the branch above, describes this verdict's upload (or the
    # two discriminators are not comparable). The condition was false when it
    # was evaluated and its premises hold now, so the upload event finished
    # rewriting the row in between — on a reused key it replaces the previous
    # run's row, and the window is the few hundred milliseconds between the
    # write and this read. Observed live on a reused key, three times in six runs.
    #
    # ⚠️ This must not fall through to the duplicate path below. That path reads
    # "the row has left MALWARE_SCANNING", which is false here, and it returns
    # 200, so nothing re-delivers: the document waits at the gate for a verdict
    # that has already been discarded, and it waits for good.
    #
    # The verdict is handled again FROM THE TOP rather than by retrying the
    # same write, because everything before the write was derived from the row
    # that was there before the rewrite — the overlaid upload time, trace id,
    # submission source and test-set id, the tenant boundary decided from that
    # submission source, and whether the condition carries a version clause.
    # Re-running re-derives all of it from the row the upload just wrote, and
    # nothing before the write has a side effect. Bounded to one re-run: if the
    # row moves again, raise and let Lambda's asynchronous retry re-deliver.
    #
    # Placed before the unapplied-refusal branch on purpose: a refusing verdict
    # in this state also has never been applied, and it should be applied
    # through the compare-and-set like any other, not unconditionally.
    if current == Status.MALWARE_SCANNING.value:
        if rewrite_retries_left > 0:
            logger.warning(
                "Malware verdict for %s lost its compare-and-set, but the row is "
                "now MALWARE_SCANNING for version %r (verdict version %r): the "
                "upload event rewrote it after the condition was evaluated. "
                "Handling the verdict again.",
                object_key,
                stored_version,
                verdict_version,
            )
            return handle_scan_result(
                event, _rewrite_retries_left=rewrite_retries_left - 1
            )
        logger.warning(
            "Malware verdict for %s lost its compare-and-set twice with the row "
            "at MALWARE_SCANNING (row version %r, verdict version %r); raising so "
            "it is re-delivered.",
            object_key,
            stored_version,
            verdict_version,
        )
        _put_metric(METRIC_SCAN_VERDICT_BEFORE_INGEST)
        raise ScanVerdictBeforeIngestError(
            f"Malware verdict for {object_key} (version {verdict_version!r}) could "
            f"not be applied: the row is at MALWARE_SCANNING but kept changing "
            f"under the compare-and-set; raising so Lambda's asynchronous retry "
            f"re-delivers it"
        )

    # ABORTED AT THE GATE: someone aborted the document while it waited for this
    # verdict. Told apart from a document aborted after it was admitted by the
    # verdict it lacks: an admitted row carries `MalwareScanTime`, a row aborted
    # at the gate never had one. Placed before the unapplied-refusal branch,
    # because that branch's alarm says the document was processed unscanned, and
    # one aborted at the gate never started.
    if current == Status.ABORTED.value and not existing.malware_scan_time:
        return _apply_verdict_to_aborted_document(
            document,
            bucket,
            object_key,
            new_status,
            reason,
            verdict_version,
            stored_version,
            event=event,
            rewrite_retries_left=rewrite_retries_left,
            alert_on_block=alert_on_block,
        )

    # ⚠️ UNAPPLIED REFUSAL: the row left MALWARE_SCANNING *without* this refusal
    # having been recorded. That is not a duplicate, and reading it as one is how
    # a THREATS_FOUND verdict gets dropped at INFO level with a metric whose name
    # says the opposite happened.
    #
    # The reachable route was Reprocess during the scan window, which built a
    # fresh QUEUED document and started the workflow; that is now refused in the
    # reprocess resolver. This branch exists anyway, because the refusal there
    # must not be the only thing standing between a detection and a silent drop —
    # any future path that moves the row out of MALWARE_SCANNING would otherwise
    # re-open it, and the three-way split above had no case for "cannot have been
    # applied".
    #
    # The refusal is applied unconditionally rather than compare-and-set: the
    # point is that the row is in an unexpected state, so there is no state to
    # pin it to, and a detection must win over whatever moved it. A document that
    # is genuinely mid-pipeline becomes QUARANTINED while its execution runs on;
    # that execution's own output is then orphaned, which is the correct trade
    # against leaving a known-infected file reported as clean.
    refusing = new_status in (Status.QUARANTINED, Status.MALWARE_SCAN_FAILED)
    already_refused = current in (
        Status.QUARANTINED.value,
        Status.MALWARE_SCAN_FAILED.value,
    )
    if refusing and not already_refused:
        logger.error(
            "Malware verdict for %s was never applied: the row is %s, not "
            "MALWARE_SCANNING, so the compare-and-set could not land it. "
            "Applying %s now — something moved this document out of the gate "
            "before a verdict existed.",
            object_key,
            current,
            new_status.value,
        )
        _put_metric(METRIC_SCAN_VERDICT_UNAPPLIED_REFUSAL)
        try:
            document_service.update_document_status(
                document.input_key,
                new_status,
                extra_attributes=_verdict_attributes(document),
            )
        except Exception as e:  # noqa: BLE001
            # Logged, metered and not raised: the metric above is the signal, and
            # raising would re-deliver a verdict whose condition cannot succeed.
            logger.error(
                "Could not apply the unapplied refusal for %s: %s", object_key, e
            )
        _handle_refusal(
            document,
            os.environ.get("INPUT_BUCKET", ""),
            object_key,
            reason,
            alert=True,
        )
        return {
            "statusCode": 200,
            "document_id": document.id,
            "malware_verdict": reason,
            "applied_late": True,
        }

    # DUPLICATE: the row has already left MALWARE_SCANNING, so this verdict was
    # applied before (delivery is at-least-once) or a human intervened.
    logger.info(
        "Duplicate malware verdict for %s: row is already %s, this verdict would "
        "have set %s",
        object_key,
        current,
        new_status.value,
    )
    _put_metric(METRIC_SCAN_VERDICT_DUPLICATE)

    # The job bookkeeping is re-attempted even on the duplicate path, and this is
    # the one recovery route it has: it is idempotent (the same file status, the
    # same all-terminal check, the same zip), and if the first delivery failed
    # partway through then without this the /Jobs batch stays IN_PROGRESS forever.
    if new_status in (Status.QUARANTINED, Status.MALWARE_SCAN_FAILED):
        _finalize_job_file_if_job_document(object_key, new_status)

    return {
        "statusCode": 200,
        "document_id": document.id,
        "malware_verdict": reason,
        "duplicate": True,
    }


def _apply_verdict_to_aborted_document(
    document,
    bucket,
    object_key,
    new_status,
    reason,
    verdict_version,
    stored_version,
    *,
    event,
    rewrite_retries_left,
    alert_on_block,
):
    """Apply a verdict to a document that was aborted while it waited for it.

    An abort at the gate is a deliberate, terminal decision, so an ADMITTING
    verdict does not undo it: nothing is sent to the queue and the row stays
    ABORTED. The verdict is still recorded on the row, as the observation that
    the file was scanned. It does not make the document runnable: the abort's
    ``MalwareAbortedBeforeVerdict`` marker is left in place, and Reprocess
    refuses on it (``idp_common.run_plan.eligibility``), because a run reads the
    object the key holds when it starts and this verdict vouches only for the
    version it scanned. That is also why an *unscannable but allowed* verdict
    raises no alert here although admitting one does: the alert on that path
    says an unscanned file entered the pipeline, and here none does.

    A REFUSING verdict is applied in full, and its status replaces ABORTED. The
    security handling -- the alert, the metrics, the /Jobs bookkeeping -- is the
    same as for a document still at the gate, and does not depend on the status
    write. The status wins over ABORTED because it is what keeps the file from
    being processed later -- Reprocess refuses QUARANTINED and MALWARE_SCAN_FAILED
    by status, whatever else the row carries -- and it says what the file is,
    which ABORTED does not. GuardDuty
    tags the object with its scan result itself, whatever this function does.

    The write is a compare-and-set on the row still being this aborted,
    unverdicted upload. If it moved (a re-upload, a concurrent delivery of the
    same verdict), the verdict is handled again from the top, once, and then
    left to Lambda's asynchronous retry.
    """
    refusing = new_status in (Status.QUARANTINED, Status.MALWARE_SCAN_FAILED)
    stored_status = new_status if refusing else Status.ABORTED
    extra_attributes = dict(_verdict_attributes(document))
    extra_attributes[":aborted"] = Status.ABORTED.value
    condition = (
        "attribute_exists(PK) AND #ObjectStatus = :aborted "
        "AND attribute_not_exists(#MalwareScanTime)"
    )
    # SET as well as compared, so a SET clause registers `#MalwareScanTime`. The
    # verdict always carries a time (the event's, or now).
    extra_attributes["MalwareScanTime"] = (
        document.malware_scan_time or datetime.now(timezone.utc).isoformat()
    )
    if version_kinds_are_comparable(verdict_version, stored_version):
        # Pinned to this upload at write time as well: the branch that routed
        # here compared versions on a read, and a re-upload can land after it.
        # Only when the two are comparable, for the reason the admission's own
        # version clause gives in `handle_scan_result`.
        condition += " AND #MalwareScanVersionId = :verdict_version"
        extra_attributes[":verdict_version"] = verdict_version
        extra_attributes["MalwareScanVersionId"] = verdict_version

    try:
        document_service.update_document_status(
            document.input_key,
            stored_status,
            condition_expression=condition,
            extra_attributes=extra_attributes,
        )
    except Exception as e:  # noqa: BLE001
        if getattr(e, "error_code", "") != "ConditionalCheckFailedException":
            raise
        if rewrite_retries_left > 0:
            logger.warning(
                "Malware verdict for aborted document %s lost its compare-and-set: "
                "the row changed after it was read. Handling the verdict again.",
                object_key,
            )
            return handle_scan_result(
                event, _rewrite_retries_left=rewrite_retries_left - 1
            )
        raise ScanVerdictBeforeIngestError(
            f"Malware verdict for aborted document {object_key} could not be "
            f"recorded: the row kept changing under the compare-and-set; raising "
            f"so Lambda's asynchronous retry re-delivers it"
        ) from e

    document.status = stored_status
    if refusing:
        logger.warning(
            "Malware verdict for %s, aborted while it waited at the gate: %s. "
            "Applying it; the document is now %s.",
            object_key,
            reason,
            stored_status.value,
        )
        _handle_refusal(document, bucket, object_key, reason, alert=alert_on_block)
        return {
            "statusCode": 200,
            "document_id": document.id,
            "malware_verdict": reason,
            "queued": False,
            "aborted_before_verdict": True,
        }

    logger.info(
        "Skipped admitting %s: it was aborted while it waited at the malware gate. "
        "Recorded its verdict (%s); it stays ABORTED and is not queued.",
        object_key,
        reason,
    )
    # A verdict arrived and was applied, so the no-verdicts alarm must hear about
    # it: a stack whose only held document was aborted would otherwise read as
    # GuardDuty having stopped answering.
    _put_metric(METRIC_SCAN_VERDICT_APPLIED)
    if reason == "clean":
        _put_metric(METRIC_SCAN_CLEAN)
    elif reason == "unscannable_allowed":
        _put_metric(METRIC_SCAN_UNSCANNABLE_ALLOWED)
    # No execution will ever start for it, so nothing else marks a /Jobs file
    # terminal; without this its batch would report IN_PROGRESS for good.
    _finalize_job_file_if_job_document(object_key, Status.ABORTED)
    return {
        "statusCode": 200,
        "document_id": document.id,
        "malware_verdict": reason,
        "queued": False,
        "aborted_before_verdict": True,
    }


def _refusal_message(document, bucket, object_key, admitted=False):
    lines = [
        (
            "An unscannable document was ADMITTED to the pipeline."
            if admitted
            else "A document was refused at the malware-scanning ingest gate."
        ),
        "",
        f"Document:        s3://{bucket}/{object_key}",
        f"Status:          {getattr(document.status, 'value', document.status)}",
        f"Scan status:     {document.malware_scan_status or 'unknown'}",
        f"Scan result:     {document.malware_scan_result or 'unknown'}",
    ]
    if document.malware_scan_threat:
        lines.append(f"Threat:          {document.malware_scan_threat}")
    if document.malware_scan_reasons:
        lines.append(f"Reasons:         {', '.join(document.malware_scan_reasons)}")
    lines.append(f"Verdict time:    {document.malware_scan_time or 'unknown'}")
    lines.append("")
    if admitted:
        lines.append(
            "GuardDuty could not scan this file and the configured policy admits "
            "unscannable documents (malware_scanning.on_unscannable=allow with the "
            "AllowUnscannableDocuments stack parameter set to true)."
        )
    else:
        lines.append(
            "The file was NOT processed. It remains in the input bucket, tagged "
            "with its GuardDuty scan result. Review it, then either delete it or "
            "— if it is a legitimate document GuardDuty could not read, such as a "
            "password-protected PDF — re-upload an unprotected copy."
        )
    return "\n".join(lines)


def _handle_refusal(document, bucket, object_key, reason, alert=True):
    """Record and announce a refusal, and stop any /Jobs batch from hanging."""
    _put_metric(METRIC_SCAN_VERDICT_APPLIED)
    _put_metric(
        METRIC_SCAN_THREATS_FOUND
        if reason == "threats_found"
        else METRIC_SCAN_UNSCANNABLE_BLOCKED
    )
    if alert:
        subject = (
            f"IDP: malware detected, document quarantined ({object_key})"
            if reason == "threats_found"
            else f"IDP: document could not be malware-scanned ({object_key})"
        )
        _publish_alert(subject, _refusal_message(document, bucket, object_key))
    _finalize_job_file_if_job_document(object_key, document.status)


def _finalize_job_file_if_job_document(object_key, status):
    """Mark a refused /Jobs API file terminal so its batch can finish.

    ``job_tracker`` is driven by Step Functions execution events, and a refused
    document never starts an execution — so without this the job's ``Files`` map
    keeps the file non-terminal, no ``results.zip`` is written, and
    ``GET /jobs/<id>`` answers ``IN_PROGRESS`` indefinitely.

    ``Status.FAILED`` is what goes into the ``Files`` map rather than the
    document's own ``QUARANTINED``/``MALWARE_SCAN_FAILED``: the terminal-status
    set that reads that map is spelled out twice — ``TERMINAL_FILE_STATUSES`` in
    ``idp_common.job_completion`` and the ``terminal`` literal in
    ``api_handler.compute_job_status`` — so a value neither knows would hang the
    job in a new way. The precise reason stays on the document row.
    """
    parsed = parse_job_document_id(object_key)
    if parsed is None:
        return
    if job_service is None:
        logger.error(
            "Cannot finalize job file for %s: no job service (TRACKING_TABLE unset)",
            object_key,
        )
        return
    job_id, filename = parsed
    output_bucket = os.environ.get("OUTPUT_BUCKET", "")
    try:
        # build_results=False: this function is the ingest gate — 128 MB, a 30 s
        # timeout, and no get/put on the output bucket, because it is invoked
        # once per upload and has never needed them. Zipping a job's outputs is
        # what `job_tracker` carries 3008 MB, 900 s and 5 GB of ephemeral storage
        # for. Granting those here would size the hot ingest path for a job it
        # almost never has to finish.
        result = finalize_job_file(
            job_id=job_id,
            filename=filename,
            status=Status.FAILED,
            job_service=job_service,
            s3_client=s3,
            output_bucket=output_bucket,
            build_results=False,
        )
        logger.info(
            "Finalized job file %s/%s after %s: %s",
            job_id,
            filename,
            getattr(status, "value", status),
            result,
        )
        if result.get("job_complete"):
            # This refusal was the last file to go terminal, so nothing else is
            # coming: `job_tracker` fires on Step Functions state changes and a
            # refused document starts no execution. Without this the job sits at
            # IN_PROGRESS for ever — the exact hang the gate's job handling
            # exists to prevent, just moved one step along.
            _delegate_job_results(job_id)
    except Exception as e:  # noqa: BLE001
        # Not raised: the document's own status is already persisted, and a retry
        # would take the duplicate path. Logged at ERROR and metered so a hung
        # batch is attributable instead of mysterious.
        logger.error(f"Failed to finalize job file {job_id}/{filename}: {e}")
        _put_metric(METRIC_SCAN_JOB_FINALIZE_FAILED)


def _delegate_job_results(job_id):
    """Ask ``job_tracker`` to build the results zip for a job this gate completed.

    An asynchronous (``Event``) invoke of the one function in the stack that is
    already resourced and granted for the job: 3008 MB, a 900 s timeout, 5 GB of
    ephemeral storage and ``S3CrudPolicy`` on the output bucket. The gate has
    none of those and should not acquire them for a path it rarely takes.

    ⚠️ **Failures here are logged and metered, never raised.** Raising would
    re-run the verdict handler, which would take the duplicate path and not
    retry this, so the retry would cost an invocation and change nothing. The
    cost of a failure is bounded: the job's file statuses are already correct, so
    the worst case is the IN_PROGRESS stall that existed before this path, now
    attributable to one named metric instead of being silent. ``job_tracker``
    also still finishes the job by its normal route whenever any *other* file in
    the batch is the last to go terminal, which is the common ordering.
    """
    function_name = os.environ.get("JOB_TRACKER_FUNCTION_NAME", "")
    if not function_name:
        # Expected on a deployment without the Jobs API: `JobTracker` is
        # conditional on DeployApiGateway, and so is this variable. A `jobs/`
        # document cannot exist there, so reaching this is a real
        # misconfiguration and is logged as one.
        logger.error(
            "Cannot delegate results for job %s: JOB_TRACKER_FUNCTION_NAME is "
            "unset, so the job will stay IN_PROGRESS",
            job_id,
        )
        _put_metric(METRIC_SCAN_JOB_FINALIZE_FAILED)
        return
    try:
        lambda_client.invoke(
            FunctionName=function_name,
            InvocationType="Event",
            Payload=json.dumps({"idpJobCompletion": {"jobId": job_id}}).encode("utf-8"),
        )
        logger.info(
            "Delegated results-zip creation for job %s to %s", job_id, function_name
        )
    except Exception as e:  # noqa: BLE001
        logger.error("Could not delegate results for job %s: %s", job_id, e)
        _put_metric(METRIC_SCAN_JOB_FINALIZE_FAILED)
