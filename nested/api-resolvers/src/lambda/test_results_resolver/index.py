# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import copy
import gzip
import json
import logging
import math
import os
import re
import time
from concurrent.futures import (
    ALL_COMPLETED,
    ThreadPoolExecutor,
)
from concurrent.futures import (
    wait as futures_wait,
)
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.types import TypeDeserializer
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError, HTTPClientError
from botocore.exceptions import ConnectionError as BotoConnectionError

from idp_common import document_scope
from idp_common import testrun_status as trs
from idp_common.cognito_groups import groups_from_claim
from idp_common.config.migrations import migrate_config
from idp_common.config_scope import scope_allows
from idp_common.dynamodb import DynamoDBClient, DynamoDBError

sqs = boto3.client("sqs")
s3 = boto3.client("s3")
athena = boto3.client("athena")

# A short-timeout S3 client for the compareTestRuns fanout only. The default
# botocore read/connect timeouts are 60s each; four parallel probes under the
# 20s dispatcher budget can therefore chain into a 60s+ tail on a slow S3
# request and 504 the entire compare response. This client is used only by
# ``_load_sample_attribute_methods`` (a UI-nicety panel that must never fault
# the parent request) — bounded to 3s connect and 4s read so worst-case 4-way
# fanout still fits well under the 20s dispatcher ceiling. Non-compare S3
# usage in this file (``get_test_results``, etc.) keeps the module-level
# ``s3`` client with defaults.
s3_bounded = boto3.client(
    "s3",
    config=BotoConfig(connect_timeout=3, read_timeout=4, retries={"max_attempts": 1}),
)

# A bounded DynamoDB client for the ``compareTestRuns`` critical path. It caps
# the DDB half of the request at 3s connect / 5s read / 2 retries — the
# module-level ``dynamodb`` resource's default 60s timeouts could burn the whole
# 20s dispatcher budget from the DDB side alone. Paths that don't share that
# budget (``get_test_results``, cache-update writes, etc.) keep the
# default-timeout module-level ``dynamodb`` resource; ``getTestRuns`` has
# ``ddb_list``, below.
#
# Both are DIRECT low-level clients: no request marshalling, no response
# unmarshalling. Callers build typed AttributeValue dicts
# (``{"PK": {"S": "..."}}``) and read typed responses; ``getTestRuns`` turns
# its rows into plain values with ``_deserialize_item``. Being a plain client
# is also what lets ``_hydrate_test_runs`` share ``ddb_list`` across threads:
# boto3 documents clients as thread-safe and resources as not.
ddb_bounded = boto3.client(
    "dynamodb",
    config=BotoConfig(connect_timeout=3, read_timeout=5, retries={"max_attempts": 2}),
)

# ``getTestRuns``'s own client, bounded tighter than ``ddb_bounded`` so that one
# call has a known worst case, ``_LIST_CALL_SECONDS``: every attempt at its
# connect and read timeouts, plus the backoff before the one retry (standard
# retry mode waits at most 1 s before a first retry). A DynamoDB call in flight
# is not interrupted, so ``getTestRuns`` issues a call only when it can return
# within the time budget; see ``_GET_TEST_RUNS_BUDGET_SECONDS``. ``ddb_bounded``,
# with ``max_attempts`` counting retries, could hold one call for 24 s.
_LIST_CONNECT_TIMEOUT_SECONDS = 1
_LIST_READ_TIMEOUT_SECONDS = 2
_LIST_ATTEMPTS = 2
_LIST_RETRY_BACKOFF_SECONDS = 1.0
_LIST_CALL_SECONDS = (
    _LIST_ATTEMPTS * (_LIST_CONNECT_TIMEOUT_SECONDS + _LIST_READ_TIMEOUT_SECONDS)
    + (_LIST_ATTEMPTS - 1) * _LIST_RETRY_BACKOFF_SECONDS
)
ddb_list = boto3.client(
    "dynamodb",
    config=BotoConfig(
        connect_timeout=_LIST_CONNECT_TIMEOUT_SECONDS,
        read_timeout=_LIST_READ_TIMEOUT_SECONDS,
        retries={"total_max_attempts": _LIST_ATTEMPTS, "mode": "standard"},
    ),
)

# Stateless, so one instance serves every thread.
_TYPE_DESERIALIZER = TypeDeserializer()


def _deserialize_item(item):
    """A typed DynamoDB item as the plain values the ``dynamodb`` resource returns."""
    return {name: _TYPE_DESERIALIZER.deserialize(value) for name, value in item.items()}


lambda_client = boto3.client("lambda")


def _invoke_mlflow_logger(test_run_id, metrics, config=None):
    """Asynchronously invoke the MLflow logger function if configured."""
    mlflow_logger_arn = os.environ.get("MLFLOW_LOGGER_FUNCTION_ARN")
    if not mlflow_logger_arn:
        return

    try:
        payload = {
            "experiment_name": test_run_id,
            "metrics": metrics,
            "params": {
                "test_run_id": test_run_id,
            },
            "tags": {
                "source": "test_results_resolver",
            },
        }

        if config:
            payload["config"] = config

        lambda_client.invoke(
            FunctionName=mlflow_logger_arn,
            InvocationType="Event",  # async, fire-and-forget
            Payload=json.dumps(payload, cls=DecimalEncoder),
        )
        logger.info(f"Invoked MLflow logger for test run: {test_run_id}")
    except Exception as e:
        logger.warning(f"Failed to invoke MLflow logger for {test_run_id}: {e}")


# Custom JSON encoder to handle Decimal objects from DynamoDB
class DecimalEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, Decimal):
            return float(obj)
        return super(DecimalEncoder, self).default(obj)


logger = logging.getLogger()


def _as_int(value):
    """DynamoDB returns numbers as Decimal; the GraphQL Int field needs an int."""
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# SQL-injection defense for Athena queries
# -----------------------------------------
# The Athena f-string queries in this file (marked `# nosec B608`) interpolate
# values that Athena does NOT support as bind parameters. Two distinct contexts
# exist and they need different defenses — conflating them was the bug behind
# issue #619:
#
# 1. IDENTIFIER context (the database name in `FROM "{database}"."table"`).
#    Defended by a strict allow-list, `_validate_sql_input()`:
#      - Pattern: ^[a-zA-Z0-9_\-./]+$  (identifiers, UUID fragments, S3 paths)
#      - No quotes (' "), no whitespace, no semicolons, no parentheses, no `*`
#        — nothing that can close the surrounding double-quoted identifier or
#        terminate the statement. (Hyphens and dots ARE allowed, since real
#        database names need them: `idp1-reporting-db`. That admits the `--`
#        digraph, which is harmless here because the value only ever appears
#        inside double quotes, where it is identifier text rather than the start
#        of a comment.)
#    Identifiers in this solution are infrastructure-controlled (a CloudFormation
#    -supplied env var), so rejecting anything outside the grammar costs nothing.
#
# 2. STRING-LITERAL context (test_run_id in `WHERE document_id LIKE '...'`).
#    test_run_id is derived from a *user-chosen test set name*, so it legally
#    contains spaces, parentheses, apostrophes and the like. Applying the
#    identifier allow-list here rejected perfectly valid runs (e.g.
#    "ConfBench (light noise)-20260813-132501") and broke their metrics
#    aggregation outright. The correct defense for a literal is escaping, not
#    an allow-list: `_sql_literal()` doubles every single quote, which is the
#    complete escape for a Trino/Presto single-quoted literal (backslash is
#    NOT an escape character there, so doubling `'` cannot be bypassed).
#    `_sql_like_prefix()` additionally neutralises the LIKE wildcards `%` and
#    `_` so a name containing them matches literally rather than broadening
#    the prefix match; its queries must pair it with `ESCAPE '\'`.
#
# Bandit's B608 flags string-built SQL generally; it cannot see that every
# interpolated value goes through one of these two helpers. Each `# nosec B608`
# annotation in this file is justified by the preceding `_validate_sql_input()`
# / `_sql_literal()` / `_sql_like_prefix()` calls.
_SAFE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_\-./]+$")

# Escape character paired with every LIKE built by `_sql_like_prefix()`.
_LIKE_ESCAPE = "\\"


def _validate_sql_input(value, name):
    """Validate that a value is safe for use in Athena SQL *identifier* context.

    See the module-level comment above for the rationale and threat model. Use
    `_sql_literal()` instead for values interpolated into a quoted string
    literal — those may legitimately contain characters rejected here.
    """
    if not value or not _SAFE_ID_PATTERN.match(value):
        raise ValueError(f"{name} contains invalid characters: {value}")
    return value


def _sql_literal(value, name):
    """Escape a value for interpolation inside an Athena single-quoted literal.

    Doubling `'` is the complete escape for a Trino/Presto string literal —
    backslash is not an escape character there, so there is no way to smuggle a
    quote past this. NUL is rejected outright since it cannot appear in a
    literal at all.
    """
    if not value:
        raise ValueError(f"{name} must not be empty")
    if "\x00" in value:
        raise ValueError(f"{name} contains invalid characters: {value!r}")
    return value.replace("'", "''")


def _sql_like_prefix(value, name):
    """Escape a value for use as a literal prefix in a `LIKE ... ESCAPE '\\'`.

    Neutralises the LIKE wildcards (`%`, `_`) as well as the escape character
    itself, so a test set name containing them matches literally instead of
    silently widening the prefix. The caller MUST append `ESCAPE '\\'` to the
    LIKE, otherwise the emitted backslashes are matched as data.
    """
    escaped = (
        value.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("%", f"{_LIKE_ESCAPE}%")
        .replace("_", f"{_LIKE_ESCAPE}_")
    )
    return _sql_literal(escaped, name)


dynamodb = boto3.resource("dynamodb")

# Per-container cache of callers' configuration scopes (see config_scope).
_user_scope_cache: dict = {}


def _caller_scope(event):
    """The API caller's configuration scope, ``None`` for unrestricted.

    Admins skip the lookup; a scope that cannot be evaluated is refused. Only
    called for an API invoke: a direct invocation carries no identity and is gated
    by IAM, the carve-out the group check above already makes.
    """
    return document_scope.resolve_caller_scope(
        document_scope.caller_claims(event),
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=dynamodb,
        cache=_user_scope_cache,
    )


def _assert_runs_in_scope(scope, test_run_ids):
    """Refuse unless every run's configuration profile is in ``scope``.

    A run is scoped by the profile it ran under, the same axis a document is: its
    results are that profile's extraction output on the test set's documents. The
    rule is ``document_scope.assert_test_runs_in_scope``, shared with the abort and
    delete operations; no read for an unrestricted caller.
    """
    if scope is None:
        return
    document_scope.assert_test_runs_in_scope(
        scope,
        test_run_ids,
        tracking_table=dynamodb.Table(os.environ["TRACKING_TABLE"]),  # type: ignore[attr-defined]
    )


def _caller_groups(event):
    """Extract the caller's Cognito groups from the (normalized) identity."""
    identity = event.get("identity") or {}
    claims = identity.get("claims") or {}
    groups = groups_from_claim(claims.get("cognito:groups"))
    return list(groups)


def handler(event, context):
    """Handle both GraphQL resolver and SQS events"""

    # Check if this is an SQS event
    if "Records" in event:
        return handle_cache_update_request(event, context)

    # Otherwise handle as GraphQL resolver
    field_name = event["info"]["fieldName"]

    # Defense-in-depth RBAC: all Test Studio read ops are Admin/Author only in
    # the AppSync schema (@aws_cognito_user_pools(cognito_groups:["Admin",
    # "Author"])). The REST dispatcher's Cognito authorizer only authenticates,
    # so re-enforce the group check here (dispatcher maps PermissionError->403).
    # Direct Lambda invocations (no 'identity' — SDK/CLI/CI automation) are
    # gated by IAM (lambda:InvokeFunction on this ARN), not Cognito groups —
    # same carve-out as abort_test_runs.
    is_api_invoke = event.get("identity") is not None
    groups = _caller_groups(event)
    if is_api_invoke and not ({"Admin", "Author"}.intersection(groups)):
        logger.warning(
            "Forbidden: caller (groups=%s) attempted %s (requires Admin/Author)",
            groups,
            field_name,
        )
        raise PermissionError(
            f"Unauthorized: {field_name} requires Admin or Author group"
        )

    # Configuration scope: a run belongs to the profile it ran under. Resolved
    # once per request, and only for an API invoke.
    scope = _caller_scope(event) if is_api_invoke else None

    if field_name == "getTestRuns":
        args = event.get("arguments", {})
        start_date_time = args.get("startDateTime")
        end_date_time = args.get("endDateTime")
        time_period_hours = args.get("timePeriodHours", 2)
        # Caller-supplied max — clamped to [1, _GET_TEST_RUNS_CEILING] in
        # ``get_test_runs``; omitted, every run in the range up to that ceiling.
        max_items = args.get("maxItems")

        if start_date_time and end_date_time:
            start_iso, end_iso = start_date_time, end_date_time
        else:
            end_iso = datetime.utcnow().isoformat() + "Z"
            start_iso = (
                datetime.utcnow() - timedelta(hours=time_period_hours)
            ).isoformat() + "Z"

        logger.info(
            f"Processing getTestRuns request: {start_iso} → {end_iso} "
            f"(maxItems={max_items})"
        )
        runs = get_test_runs(start_iso, end_iso, max_items=max_items)
        if scope is None:
            return runs
        # Filtered rather than refused: the listing is the Test Studio landing
        # view, and a scoped Author is entitled to the runs of their own profiles.
        return [
            run
            for run in runs
            if scope_allows(scope, (run or {}).get("configVersion"))
        ]
    elif field_name == "getTestRun":
        args = event["arguments"]
        test_run_id = args["testRunId"]
        # The captured configuration is returned only when asked for (#2701): on a
        # profile with one class per document it is most of the reply, and the
        # reply's budget is what bounds how much per-field detail fits. Only a
        # literal ``true`` counts, so a direct invoke passing the string "false"
        # is not read as a request for it.
        include_config = args.get("includeConfig") is True
        logger.info(
            f"Processing getTestRun request for test run: {test_run_id} "
            f"(includeConfig={include_config})"
        )
        _assert_runs_in_scope(scope, [test_run_id])
        result = get_test_results(test_run_id, include_config=include_config)
        _fit_test_run_reply(result, include_config=include_config)
        return result
    elif field_name == "getTestRunStatus":
        test_run_id = event["arguments"]["testRunId"]
        logger.info(f"Processing getTestRunStatus request for test run: {test_run_id}")
        _assert_runs_in_scope(scope, [test_run_id])
        return get_test_run_status(test_run_id)
    elif field_name == "compareTestRuns":
        test_run_ids = event["arguments"]["testRunIds"]
        logger.info(f"Processing compareTestRuns request for test runs: {test_run_ids}")
        _assert_runs_in_scope(scope, test_run_ids or [])
        return compare_test_runs(test_run_ids)

    raise ValueError(f"Unknown field: {field_name}")


# The run-status derivation lives in ``idp_common.testrun_status``, which is
# its single home. It used to be spelled out here, and the abort path carried a
# second copy; a value classified in neither pinned runs at EVALUATING forever,
# which happened twice in one release cycle (``TIMED_OUT``, then ``DISABLED``
# — #1330). The remedy adopted then was a closure test over the copies, which
# keeps the copies honest but does not stop a third consumer being written
# against its own. This resolver and the scheduled sweeper that advances runs no
# client is watching (#1620) both call it. The abort path does not: it runs
# without an idp_common layer, so it keeps a literal set, held to this one by
# ``test_both_readers_of_an_evaluation_status_agree``. Editing the shared sets is
# therefore not sufficient on its own — that test names the second site.
#
# The names below stay private to this module so its remaining call sites and
# tests read unchanged; the sets they point at are the shared ones. Read the
# reasoning for each classification in ``idp_common/testrun_status.py``, not
# here — a summary in two places is how the copies started.
#
# ``_METRICS_ELIGIBLE_STATUSES`` and ``_normalized_eval_status`` used to sit here
# too. Both were read only by the counting loop this module no longer owns, so
# they are gone rather than kept as aliases nothing calls: a private wrapper with
# no caller is indistinguishable from one whose caller was lost, and the next
# reader would have to establish which.
_EVAL_STATUS_SETTLED = trs.EVAL_STATUS_SETTLED
_EVAL_STATUS_UNSUCCESSFUL = trs.EVAL_STATUS_UNSUCCESSFUL
_EVAL_STATUS_IN_FLIGHT = trs.EVAL_STATUS_IN_FLIGHT


def _ran_with_evaluation_disabled(item):
    """Did this run process its documents with evaluation switched off?

    Decompresses the captured config, so call it only when the cheap signals are
    exhausted — and deliberately **not** from ``_awaiting_metrics``, whose
    answer has to be the same for three callers and so must come off the run
    record; see the warning there.
    """
    return trs.ran_with_evaluation_disabled(item)


def _awaiting_metrics(item, status):
    """Is this run finished but still missing its cached aggregate metrics?

    The single definition of the condition behind the ``EVALUATING`` badge. Two
    resolvers surface that badge — ``_build_test_run_list`` (the Executions
    list) and ``get_test_run_status`` (the per-row poll). ``get_test_results``
    reports the stored status and decides its own enqueue from the cache's own
    shape. Issue #619 was diagnosed through the resulting confusion: the badge
    said EVALUATING while the file counts said every document was processed and
    none was evaluating, because "terminal but no metrics" and "actually
    evaluating" render identically.
    """
    return trs.awaiting_metrics(item, status)


def _is_draft_labeling_run(item):
    """True for a run that CREATES a baseline rather than being scored against one."""
    return trs.is_draft_labeling_run(item)


def _display_status(item, status):
    """Map a true run status to the status reported to the UI.

    A finished run with no cached metrics reports ``EVALUATING``, because the
    aggregation genuinely is still outstanding — but note the caller is
    responsible for making sure something will actually *do* that aggregation.
    ``get_test_run_status`` and ``get_test_results`` pair this with
    ``_queue_cache_update``; ``_build_test_run_list`` deliberately does not (see
    its own comment), since it renders many runs at once.
    """
    return "EVALUATING" if _awaiting_metrics(item, status) else status


# How long one enqueued cache update suppresses further enqueues for the same
# run. Aggregation re-reads every document's results.json from S3, so it can take
# minutes on a large run; this window keeps concurrent readers (and repeat visits
# to the results page) from stacking up redundant duplicate work, while still
# letting a run whose aggregation genuinely failed retry on a later view.
#
# Shared with the sweeper (#1620), which writes the same attribute under the same
# condition — so a sweep and a page load arriving together collapse to one
# aggregation instead of racing. The window and the attribute name are therefore
# a contract between two Lambdas, not a local tuning knob.
_CACHE_UPDATE_THROTTLE_SECONDS = trs.CACHE_UPDATE_THROTTLE_SECONDS


def _cache_update_recently_queued(
    item, throttle_seconds=_CACHE_UPDATE_THROTTLE_SECONDS
):
    """Cheap in-memory read of the throttle window from an already-fetched item.

    ``_claim_cache_update_slot`` remains the authoritative guard — only its
    conditional write is atomic against concurrent invocations. This is purely an
    optimisation for the common case: ``get_test_run_status`` is polled every 5
    seconds per in-progress run by the UI, and for a run that is stuck awaiting
    metrics every one of those polls would otherwise issue a conditional
    ``update_item`` that is almost always rejected — and a rejected conditional
    write still consumes write capacity. Callers that already hold the metadata
    item can skip that write entirely.

    Returns False whenever the answer is not clearly "yes" (no timestamp,
    unparseable timestamp), so an unreadable value degrades to attempting the
    authoritative claim rather than silently suppressing recovery.
    """
    queued_at = item.get(trs.CACHE_UPDATE_QUEUED_AT_ATTR)
    if not queued_at or not throttle_seconds:
        return False
    try:
        parsed = datetime.fromisoformat(queued_at)
    except (TypeError, ValueError):
        logger.warning(
            f"Unparseable CacheUpdateQueuedAt {queued_at!r}; "
            "falling through to the conditional claim"
        )
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - parsed).total_seconds()
    return 0 <= age < throttle_seconds


def _claim_cache_update_slot(test_run_id, throttle_seconds):
    """Atomically claim the right to enqueue a cache update for this run.

    Returns True if the caller won the claim, False if another invocation
    already enqueued one inside the throttle window. Implemented as a
    conditional write on ``CacheUpdateQueuedAt`` so that concurrent Lambda
    invocations — three of them raced during the issue #619 incident, each
    firing its own redundant aggregation — collapse to a single enqueue.

    Fails *open* (returns True) on any unexpected DynamoDB error: a broken
    throttle must never be able to block a legitimate recompute.
    """
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(seconds=throttle_seconds)).isoformat()
    try:
        table = dynamodb.Table(os.environ["TRACKING_TABLE"])  # type: ignore[attr-defined]
        # Attribute named from the shared constant, not spelled inline: the
        # sweeper claims the same slot, and a rename on one side only would let
        # both enqueue the same aggregation while each believed it held the claim.
        attr = trs.CACHE_UPDATE_QUEUED_AT_ATTR
        table.update_item(
            Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"},
            UpdateExpression=f"SET {attr} = :now",
            ConditionExpression=(
                f"attribute_not_exists({attr}) OR {attr} < :cutoff"
            ),
            ExpressionAttributeValues={":now": now.isoformat(), ":cutoff": cutoff},
        )
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        logger.warning(
            f"Cache-update throttle check failed for {test_run_id}, "
            f"enqueueing anyway: {e}"
        )
        return True
    except Exception as e:
        logger.warning(
            f"Cache-update throttle check failed for {test_run_id}, "
            f"enqueueing anyway: {e}"
        )
        return True


def _queue_cache_update(test_run_id, throttle_seconds=_CACHE_UPDATE_THROTTLE_SECONDS):
    """Enqueue an async metrics (re-)aggregation for a test run.

    Best-effort: a failure to enqueue must never fail the read that triggered
    it — the caller still serves whatever cached metrics it has, and the next
    view retries. Consumed by handle_cache_update_request in this same Lambda.

    Enqueues are throttled per run (see ``_claim_cache_update_slot``); pass
    ``throttle_seconds=0`` to force one through.
    """
    try:
        queue_url = os.environ.get("TEST_RESULT_CACHE_UPDATE_QUEUE_URL")
        if not queue_url:
            logger.warning(
                f"TEST_RESULT_CACHE_UPDATE_QUEUE_URL not set; cannot queue "
                f"cache update for {test_run_id}"
            )
            return False
        if throttle_seconds and not _claim_cache_update_slot(
            test_run_id, throttle_seconds
        ):
            logger.info(
                f"Cache update for test run {test_run_id} already enqueued within "
                f"the last {throttle_seconds}s; skipping duplicate"
            )
            return False
        sqs.send_message(
            QueueUrl=queue_url,
            MessageBody=json.dumps({"testRunId": test_run_id}),
        )
        logger.info(f"Queued cache update for test run: {test_run_id}")
        return True
    except Exception as e:
        logger.warning(f"Failed to queue cache update for {test_run_id}: {e}")
        return False


def handle_cache_update_request(event, context):
    """Process SQS messages to calculate and cache test result metrics"""

    for record in event["Records"]:
        try:
            message = json.loads(record["body"])
            test_run_id = message["testRunId"]

            logger.info(f"Processing cache update for test run: {test_run_id}")

            # Calculate metrics
            aggregated_metrics = _aggregate_test_run_metrics(test_run_id)

            # Cache the metrics (including new confidence_metrics from Stickler v0.4.0+)
            metrics_to_cache = {
                "overallAccuracy": aggregated_metrics.get("overall_accuracy"),
                "weightedOverallScores": aggregated_metrics.get(
                    "weighted_overall_scores", {}
                ),
                # Falls back to computing the mean locally so the field is populated
                # on the Athena aggregation path too, which has no aggregation
                # Lambda to supply it.
                "avgWeightedOverallScore": _resolve_avg_weighted_overall_score(
                    aggregated_metrics.get("avg_weighted_overall_score"),
                    aggregated_metrics.get("weighted_overall_scores"),
                ),
                "averageConfidence": aggregated_metrics.get("average_confidence"),
                "confidenceMetrics": aggregated_metrics.get("confidence_metrics"),
                "accuracyBreakdown": aggregated_metrics.get("accuracy_breakdown", {}),
                "confusionMatrix": aggregated_metrics.get("confusion_matrix", {}),
                "fieldMetrics": aggregated_metrics.get("field_metrics", {}),
                "splitClassificationMetrics": aggregated_metrics.get(
                    "split_classification_metrics", {}
                ),
                "gradedPacketMetrics": aggregated_metrics.get(
                    "graded_packet_metrics", {}
                ),
                # Per-section classification mismatches. Only the aggregation
                # Lambda computes them, and the Athena fallback keeps them when it
                # does, so they are absent only when it is not configured, fails or
                # predates the field — hence the default rather than a KeyError.
                "classificationErrors": aggregated_metrics.get(
                    "classification_errors", {}
                ),
                # Documents whose sections all had no extractable schema were
                # dropped from ``weighted_overall_scores`` upstream; expose the
                # count so the UI can render "N excluded" next to the
                # histogram instead of leaving the drop from filesCount
                # unexplained.
                "excludedDocumentCount": aggregated_metrics.get(
                    "excluded_document_count", 0
                ),
                "totalCost": aggregated_metrics.get("total_cost", 0),
                "costBreakdown": aggregated_metrics.get("cost_breakdown", {}),
            }

            table = dynamodb.Table(os.environ["TRACKING_TABLE"])  # type: ignore[attr-defined]
            storage = _write_cached_metrics(table, test_run_id, metrics_to_cache)

            logger.info(
                f"Successfully cached metrics for test run: {test_run_id} "
                f"(storage: {storage})"
            )

        except Exception as e:
            logger.error(
                f"Failed to process cache update for {record.get('body', 'unknown')}: {e}"
            )
            # Don't raise - let other messages in batch continue processing


# The parts of a cached ``testRunResult`` whose size grows with the number of
# fields in the schema or of documents in the run. The other keys are a fixed
# handful of numbers: the figures the run list, the comparison and the results
# page headline read. A run over a schema with thousands of fields (ExtractBench
# Pro has one class per document) produces a ``fieldMetrics`` and
# ``confidenceMetrics`` that, uncompressed, exceed DynamoDB's 400 KB item limit
# on their own, and the run then had no cached figures at all (#2663).
_CACHE_DETAIL_KEYS = (
    "weightedOverallScores",
    "confidenceMetrics",
    "fieldMetrics",
    "splitClassificationMetrics",
    "gradedPacketMetrics",
    "classificationErrors",
    "costBreakdown",
)
# Binary attribute beside ``testRunResult`` holding the detail keys as gzip JSON,
# written only when the inline form does not fit. Named apart from
# ``testRunResult`` so the run list's projection and the sweeper's, which read
# only whether a cache exists, never fetch it.
_CACHE_DETAIL_ATTR = "testRunResultDetail"
# Key in ``testRunResult`` listing the detail keys that were dropped from the cache:
# the compressed form did not fit the item, or the detail was over the
# cached-detail ceiling (``_CACHE_DETAIL_MAX_BYTES``). A reply can add to it when a
# part does not fit the response (``_fit_comparison_to_budget``). Absent when nothing
# was dropped.
_CACHE_OMITTED_KEY = "omittedDetail"


def _item_too_large(error):
    """Whether a DynamoDB write was refused because the item exceeds 400 KB.

    That refusal is deterministic: retrying the same write fails the same way,
    so it is told apart from every other ``ClientError``.
    """
    if not isinstance(error, ClientError):
        return False
    details = error.response.get("Error", {})
    return details.get(
        "Code"
    ) == "ValidationException" and "maximum allowed size" in str(
        details.get("Message", "")
    )


def _detail_default(key):
    """The value a detail key reads as when it holds no data."""
    return None if key == "confidenceMetrics" else {}


# Ceiling on the uncompressed size of the detail a compressed write stores,
# measured as compact JSON. The item limit bounds only the compressed bytes, and
# per-field metric JSON compresses many times over, so without this the cache could
# hold far more detail than any reply can carry. 3 MB holds the detail of a full
# ExtractBench Pro run (about 2.4 MB, most of it ``fieldMetrics``); a ceiling below
# that drops detail whose compressed form fits the item many times over. It does
# not bound a reply: ``getTestRun`` and ``compareTestRuns`` are each fitted to the
# Lambda response limit when they are returned (``_TEST_RUN_RESPONSE_BUDGET_BYTES``).
# A detail over this size is treated as not fitting and goes to the next omission
# step.
_CACHE_DETAIL_MAX_BYTES = 3_000_000

# What the compressed form drops, cumulatively and in this order, when even it
# does not fit: the two maps with one entry per field first, since they are
# what grows with the schema, and everything else last.
_CACHE_OMISSION_STEPS = (
    (),
    ("fieldMetrics",),
    ("fieldMetrics", "confidenceMetrics"),
    _CACHE_DETAIL_KEYS,
)


def _write_cached_metrics(table, test_run_id, metrics_to_cache):
    """Store ``metrics_to_cache`` on the run's metadata item in the first form
    that fits, and return the name of that form.

    1. ``inline``: everything in ``testRunResult``, as before.
    2. ``compressed``: the detail keys (``_CACHE_DETAIL_KEYS``) as one gzip
       Binary attribute and the headline figures inline. Lossless; the read
       path merges them back.
    3. ``compressed-omitting-<keys>``: the same, with detail keys dropped in
       ``_CACHE_OMISSION_STEPS`` order and listed under ``omittedDetail``, down
       to the headline figures alone.

    A later form is tried only when DynamoDB refuses the earlier one for size,
    which is deterministic, or when the detail is over
    ``_CACHE_DETAIL_MAX_BYTES`` uncompressed; any other refusal is raised at
    once. Compressed detail is serialised as JSON, so its numbers round-trip
    through float rather than the exact ``Decimal`` the inline form stores; the
    headline figures are always inline and keep their exact values. Every form
    yields every key of ``metrics_to_cache`` on read (a dropped key as its empty
    value), which keeps the staleness check in ``get_test_results`` from
    re-queuing the run. Each write also removes what an earlier write left in
    the other attribute, so a stale detail blob never overrides fresh figures.

    The attempt counter is cleared in the same write that records the result,
    because the sweeper reads it as *consecutive* failures when sizing its
    backoff. ``ADD`` only ever increments it, so left in place it becomes a
    lifetime total: a run that failed a few times, succeeded, and later needs
    recomputing — a release adding a key to these metrics, or a cache
    invalidation — would be deferred by up to a day on the strength of failures
    that are over. Clearing it here is what makes the counter mean what the
    throttle reads.
    """
    key = {"PK": f"testrun#{test_run_id}", "SK": "metadata"}
    attempts = trs.CACHE_UPDATE_ATTEMPTS_ATTR

    try:
        table.update_item(
            Key=key,
            UpdateExpression=(
                f"SET testRunResult = :metrics REMOVE {attempts}, {_CACHE_DETAIL_ATTR}"
            ),
            ExpressionAttributeValues={":metrics": float_to_decimal(metrics_to_cache)},
        )
        return "inline"
    except ClientError as e:
        if not _item_too_large(e):
            raise
        logger.warning(
            f"Cached metrics for test run {test_run_id} exceed the DynamoDB item "
            "size limit inline; storing the per-field detail compressed"
        )

    headline = {
        k: v for k, v in metrics_to_cache.items() if k not in _CACHE_DETAIL_KEYS
    }
    # Which limit pushed the write past each omission step, so the log names the
    # real cause: the cached-detail ceiling, the DynamoDB item, or both.
    limits_hit = []
    for omitted in _CACHE_OMISSION_STEPS:
        cached = dict(headline)
        # Only the parts that held data are recorded as dropped: a run with no
        # packets or no classification step has those keys as empty maps, and
        # the results page would otherwise say they "could not be stored" when
        # there was nothing to store (#2687).
        dropped = [k for k in omitted if metrics_to_cache.get(k)]
        if dropped:
            cached[_CACHE_OMITTED_KEY] = dropped
        detail = {
            k: metrics_to_cache.get(k) for k in _CACHE_DETAIL_KEYS if k not in omitted
        }
        encoded = json.dumps(detail, cls=DecimalEncoder, separators=(",", ":")).encode(
            "utf-8"
        )
        if len(encoded) > _CACHE_DETAIL_MAX_BYTES:
            if "the cached-detail ceiling" not in limits_hit:
                limits_hit.append("the cached-detail ceiling")
            logger.warning(
                f"Cached metrics detail for test run {test_run_id} is "
                f"{len(encoded)} bytes uncompressed omitting {list(omitted)}, over "
                f"the {_CACHE_DETAIL_MAX_BYTES}-byte cached-detail ceiling"
            )
            continue
        blob = gzip.compress(encoded)
        try:
            table.update_item(
                Key=key,
                UpdateExpression=(
                    f"SET testRunResult = :metrics, {_CACHE_DETAIL_ATTR} = :detail "
                    f"REMOVE {attempts}"
                ),
                ExpressionAttributeValues={
                    ":metrics": float_to_decimal(cached),
                    ":detail": blob,
                },
            )
        except ClientError as e:
            if not _item_too_large(e):
                raise
            logger.warning(
                f"Cached metrics for test run {test_run_id} exceed the DynamoDB "
                f"item size limit compressed ({len(blob)} bytes) omitting "
                f"{list(omitted)}"
            )
            if "the DynamoDB item limit" not in limits_hit:
                limits_hit.append("the DynamoDB item limit")
            continue
        if omitted:
            logger.warning(
                f"Test run {test_run_id}: cached without "
                f"{dropped or list(omitted)} to stay within "
                f"{' and '.join(limits_hit)}; headline figures are kept"
            )
            return "compressed-omitting-" + "+".join(omitted)
        return "compressed"

    # The rest of the metadata item (the captured configuration, the Files
    # list) is what fills it. Retrying cannot help, so this is said distinctly
    # rather than in the generic failure line, and nothing more is attempted.
    logger.error(
        f"Test run {test_run_id}: metadata item exceeds the DynamoDB item size "
        "limit even with only headline metrics cached; not retryable"
    )
    raise ValueError(f"Cached metrics for test run {test_run_id} do not fit")


def _with_cached_detail(metadata, cached_metrics):
    """``cached_metrics`` with the compressed detail keys merged back in.

    A key listed under ``omittedDetail`` reads as its empty value. An unreadable
    blob is logged and every detail key reads as empty, so a corrupt attribute
    degrades the run's detail panels rather than its headline figures.
    """
    blob = metadata.get(_CACHE_DETAIL_ATTR)
    if blob is None:
        return cached_metrics
    empty = {k: _detail_default(k) for k in _CACHE_DETAIL_KEYS}
    raw = blob if isinstance(blob, bytes) else bytes(blob)
    try:
        detail = json.loads(gzip.decompress(raw).decode("utf-8"), parse_float=Decimal)
    except Exception as e:
        logger.error(f"Failed to decompress cached test run metrics detail: {e}")
        detail = {}
    return {**empty, **cached_metrics, **detail}


def _omitted_detail(cached_metrics):
    """The detail keys ``cached_metrics`` records as dropped, in ``_CACHE_DETAIL_KEYS``
    order, so two runs that lost the same parts get the same notice wording.

    Only names from ``_CACHE_DETAIL_KEYS`` are returned, so the field carries a
    closed vocabulary the UI can label, whatever the stored list holds.
    """
    stored = cached_metrics.get(_CACHE_OMITTED_KEY)
    if not isinstance(stored, (list, tuple)):
        return []
    return [key for key in _CACHE_DETAIL_KEYS if key in stored]


def _average_weighted_overall_score(doc_weighted_scores):
    """Mean of the per-document weighted overall scores, or None if there are none.

    Mirrors ``average_weighted_overall_score`` in the test execution aggregation Lambda.
    Kept here as a fallback for the two cases where that Lambda's value isn't
    available: the Athena aggregation path, and test runs whose metrics were
    cached before ``avgWeightedOverallScore`` existed. Coerces via ``float`` because
    cached scores come back from DynamoDB as ``Decimal``.

    Only finite numbers count, matching both the aggregation Lambda's copy and the
    UI's ``parseWeightedOverallScoresFinite``, so all three arrive at the same
    number for the same map.
    """
    if not doc_weighted_scores:
        return None
    scores = [
        float(score)
        for score in doc_weighted_scores.values()
        if isinstance(score, (int, float, Decimal)) and math.isfinite(score)
    ]
    if not scores:
        return None
    return sum(scores) / len(scores)


def _resolve_avg_weighted_overall_score(supplied, doc_weighted_scores):
    """Prefer the run-level average already computed upstream; recompute if absent.

    Tested against ``is None`` rather than for truthiness on purpose: a run where
    every document scored 0.0 has a legitimate average of 0.0, and a falsy check
    would discard it and recompute — which yields ``None`` whenever the
    per-document map is itself missing from the cache, turning a real "0" into
    "unknown". ``float`` normalises the DynamoDB ``Decimal`` so the field has one
    type across both response paths.
    """
    if supplied is not None:
        return float(supplied)
    return _average_weighted_overall_score(doc_weighted_scores)


def float_to_decimal(obj):
    """Convert float values to Decimal for DynamoDB storage"""
    if isinstance(obj, float):
        return Decimal(str(obj))
    elif isinstance(obj, dict):
        return {k: float_to_decimal(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [float_to_decimal(v) for v in obj]
    return obj


def _iter_completed_doc_keys(test_run_id, limit=5):
    """Yield up to ``limit`` completed ``ObjectKey`` values for a test run.

    Reads the testrun's ``Files`` list from ``testrun#{id}`` metadata and
    probes each candidate document with ``BatchGetItem`` on the
    ``doc#{test_run_id}/{file_name}`` PK. The doc row's ``ObjectKey`` is
    ``{test_run_id}/{file_name}``, matching the naming used everywhere else
    in this file (see ``_count_completed_documents``), so the panel's S3
    key template (``{ObjectKey}/evaluation/results.json``) resolves.

    Previously this ran an unbounded paginated ``Scan`` with client-side
    ``begins_with(PK, "doc#{run_id}")`` filter, then discarded all but
    ``limit`` results. On a mature tracking table (tens of thousands of
    doc rows) each Scan exceeded the 29s API Gateway dispatcher timeout
    and returned 504 for the whole Compare Test Runs page. The docstring
    that ruled out ``Files`` claimed it "built ``{file_name}/evaluation/
    results.json`` paths that 404" — that was a missing ``{test_run_id}/``
    prefix in the first attempt, not a property of ``Files`` itself.
    Sorting the ``Files`` list also gives the determinism the Scan
    pagination was added to guarantee.
    """
    # Use the ``ddb_bounded`` client (3s connect / 5s read) rather than
    # ``dynamodb.meta.client``'s default 60s timeouts — this probe is on
    # the same ``compare_test_runs`` fanout as the S3 read below (which
    # uses ``s3_bounded``), and default DDB timeouts would let a slow
    # tracking-table query burn the whole 20s dispatcher budget from the
    # DDB side even after S3 was bounded. Clients are documented thread-
    # safe so the module-level shared instance is reused across the up-to-4
    # ThreadPoolExecutor workers.
    try:
        ddb_client = ddb_bounded
        table_name = os.environ["TRACKING_TABLE"]
    except Exception as e:
        logger.warning(
            f"Could not open tracking table for {test_run_id}: {e}. "
            f"Comparator diff will be empty for this run."
        )
        return

    try:
        meta_response = ddb_client.get_item(
            TableName=table_name,
            Key={
                "PK": {"S": f"testrun#{test_run_id}"},
                "SK": {"S": "metadata"},
            },
        )
    except Exception as e:
        logger.warning(
            f"Could not read testrun#{test_run_id} metadata: {e}. "
            f"Comparator diff will be empty for this run."
        )
        return

    # Accept both L (list of strings — the shape the test_runner writes via
    # the boto3 resource client) and SS (string set — the shape some legacy
    # runs and manual DDB imports use). An L-only read silently returned
    # an empty file list for those runs, blanking the Comparator Changes
    # panel with no visible cause. Both shapes convert to a Python list.
    files_attr = meta_response.get("Item", {}).get("Files", {})
    if "L" in files_attr:
        files = [
            entry.get("S") for entry in files_attr.get("L", []) if entry.get("S")
        ]
    elif "SS" in files_attr:
        files = [s for s in files_attr.get("SS", []) if s]
    else:
        files = []
    if not files:
        return

    # Dedupe before building BatchGetItem keys — DynamoDB rejects a request
    # that contains duplicate keys with ``ValidationException``, so a Files
    # list with any duplicate entry (from a re-upload without cleanup, or
    # a manual DDB edit) would fail the whole request and reduce the
    # Comparator Changes panel to empty for the run. ``dict.fromkeys``
    # dedupes while preserving order, and we then sort — the sort is what
    # gives two runs of the same test set the same representative doc.
    unique_files = list(dict.fromkeys(files))

    # Sorted iteration gives deterministic candidate ordering — two runs of
    # the same test set otherwise probe documents in different orders and
    # the Comparator Changes panel could pick different-shape samples.
    # Cap the search at ``_ITER_SAMPLE_MAX_PROBE`` files so a large test
    # set with sparse completion doesn't blow the compare dispatcher
    # budget: a 5,000-file run with the first 4,900 files still processing
    # would otherwise page through 50 BatchGetItem calls at ~1-8s each
    # (throttling + retry backoff) just to find ``limit=5`` completed
    # docs. 500 keys is 5 batches, well inside the fanout deadline; if
    # that isn't enough completed docs, the panel gets fewer samples
    # (or none) but the compare response still returns on time.
    _ITER_SAMPLE_MAX_PROBE = 500
    doc_keys = [
        f"{test_run_id}/{file_name}" for file_name in sorted(unique_files)
    ][:_ITER_SAMPLE_MAX_PROBE]

    # BatchGetItem in 100-key chunks. Small runs (~5-10 docs) resolve in a
    # single call. UnprocessedKeys are re-issued with capped exponential
    # backoff — under throttling the pre-retry code silently omitted
    # completed docs, which meant two identical compare_test_runs calls
    # could pick different-shape sample docs and report false schema
    # drift on the panel.
    yielded = 0
    for i in range(0, len(doc_keys), 100):
        if yielded >= limit:
            return
        batch = doc_keys[i : i + 100]
        collected_items = []
        pending = {
            "Keys": [{"PK": {"S": f"doc#{dk}"}, "SK": {"S": "none"}} for dk in batch]
        }
        # ``break`` on failure rather than ``return``: an exception on
        # retry N > 0 must still let the outer loop process items that
        # attempt 0 collected — the ``return`` variant discarded them,
        # so a transient throttle mid-batch could silently blank
        # previously-collected completed docs from the sample.
        for attempt in range(6):
            try:
                response = ddb_client.batch_get_item(RequestItems={table_name: pending})
            except Exception as e:
                logger.warning(
                    f"BatchGetItem for doc#{test_run_id}/* failed: {e}. "
                    f"Comparator diff may be short for this run."
                )
                break
            collected_items.extend(response.get("Responses", {}).get(table_name, []))
            pending = response.get("UnprocessedKeys", {}).get(table_name)
            if not pending or not pending.get("Keys"):
                break
            # Skip the trailing sleep on the final attempt — the ``range``
            # exhausts and we exit via the ``for/else``, so sleeping there
            # burns latency for nothing.
            if attempt < 5:
                time.sleep(min(0.05 * (2**attempt), 0.5))
        else:
            logger.warning(
                f"BatchGetItem for doc#{test_run_id}/* still had "
                f"{len(pending.get('Keys', []))} unprocessed keys after 6 "
                f"attempts; sample may be incomplete."
            )
        # Preserve the sorted batch order — batch_get_item does not
        # guarantee response order. Normalize EvaluationStatus casing —
        # the sibling ``_count_completed_documents`` reads the same field
        # with ``.upper()`` (writers have historically been inconsistent
        # about casing on ABORTED-then-recovered runs), so this probe
        # must apply the same normalization or same-source rows are
        # classified differently by the two callers.
        completed_object_keys: set[str] = set()
        for item in collected_items:
            eval_status = item.get("EvaluationStatus", {}).get("S", "").upper()
            if eval_status != "COMPLETED":
                continue
            doc_key = item.get("ObjectKey", {}).get("S")
            if isinstance(doc_key, str) and doc_key:
                completed_object_keys.add(doc_key)
        for doc_key in batch:
            if yielded >= limit:
                return
            if doc_key in completed_object_keys:
                yield doc_key
                yielded += 1


def _load_sample_attribute_methods(test_run_id):
    """Read one representative document's ``results.json`` for a test run
    and flatten to ``{section.attribute -> {method, threshold, source}}``.

    Backs the Comparator Changes panel on the Compare Test Runs page:
    surfaces per-attribute Stickler comparator choice AND its provenance
    (``configured`` / ``auto-inferred``) so the UI can highlight the
    subset of attributes whose comparator or source differs between two
    runs. Reads the FIRST completed doc's ``results.json`` — the
    provenance is a property of the config + Stickler version, not of
    the individual document, so one doc is representative for the whole
    run's schema. Continues probing candidates if the first doc's file
    parses but yields zero attributes (a Stickler shape drift or a
    section-exclusion edge case).

    Returns ``{}`` on any read/parse failure — the panel then renders
    empty rather than blocking the whole compare_test_runs response,
    which serves many other pieces of information.
    """
    output_bucket = os.environ.get("OUTPUT_BUCKET")
    if not output_bucket:
        logger.info(
            "OUTPUT_BUCKET env var not set — skipping sample-attribute methods load"
        )
        return {}

    # Mirrors idp_common.evaluation.contract.EVALUATION_RESULTS_KEY_TEMPLATE
    # (kept literal here to avoid pulling the whole evaluation package into
    # this resolver's Lambda dependency graph — the resolver is not on the
    # evaluation critical path). If the template shape ever changes, this
    # string and the constant in ``contract.py`` must move together.
    for doc_key in _iter_completed_doc_keys(test_run_id, limit=5):
        results_s3_key = f"{doc_key}/evaluation/results.json"
        try:
            # Explicitly close the StreamingBody after reading so the
            # underlying urllib3 connection is released promptly under the
            # 4-way parallel fanout that ``compare_test_runs`` uses.
            # CPython would GC-close on assignment eventually, but under
            # concurrent load or on non-CPython runtimes a leaked
            # connection compounds — the try/finally makes the release
            # deterministic without changing behaviour on the happy path.
            response = s3_bounded.get_object(
                Bucket=output_bucket, Key=results_s3_key
            )
            try:
                body = response["Body"].read()
            finally:
                response["Body"].close()
            eval_data = json.loads(body)
        except Exception as e:  # noqa: BLE001
            # Broad ``except`` matches the "returns {} on any read/parse
            # failure" contract in the docstring. Narrowing to (ClientError,
            # ValueError, KeyError) missed ``ReadTimeoutError`` — a subclass
            # of ``BotoCoreError``, NOT ``ClientError`` — which would fault
            # the entire compare_test_runs response on a transient S3 hiccup.
            # The panel is a UI nicety, it must never break the parent request.
            logger.warning(
                f"results.json not readable at "
                f"s3://{output_bucket}/{results_s3_key}: {e}"
            )
            continue

        methods = {}
        for section in eval_data.get("section_results") or []:
            # Diff key is ``{document_class}.{attribute_name}`` — NOT
            # ``{section_id}.{attribute_name}`` and NOT the bare
            # attribute name. Two reasons:
            #
            #  * section_id is a run-instance detail (position in the
            #    document) and shifts across differently-sectioned
            #    samples, so keying by it produces one-sided drift on
            #    every same-test-set compare that happens to pick
            #    differently-shaped docs.
            #  * The bare attribute name COLLIDES across classes in a
            #    multi-class packet — an ``Amount`` field on an
            #    ``Invoice`` section and an ``Amount`` field on a
            #    ``Receipt`` section have DIFFERENT schemas / comparators,
            #    but a name-only key would flatten them into the same
            #    entry and the last-written value would silently win,
            #    hiding real cross-class differences.
            #
            # ``{document_class}.{attribute_name}`` is the right level:
            # same-class sections carry the same schema (so collapsing
            # them is correct), different-class sections stay distinct.
            document_class = section.get("document_class") or ""
            for attr in section.get("attributes") or []:
                name = attr.get("name")
                if not name:
                    continue
                attr_key = f"{document_class}.{name}" if document_class else name
                # ``comparator_type`` is Stickler's class name (e.g.
                # ``FuzzyComparator``); ``evaluation_method`` is the display
                # string. Prefer the class name for the diff key so two runs
                # that differ only in the threshold-suffix format still compare
                # equal on comparator identity.
                methods[attr_key] = {
                    "comparator": attr.get("comparator_type")
                    or attr.get("evaluation_method"),
                    "threshold": attr.get("evaluation_threshold"),
                    "source": attr.get("inference_source"),
                    "why": attr.get("inference_why"),
                }
        if methods:
            return methods
        # Zero attributes on a parseable file — likely a section-excluded doc
        # or a shape drift. Try the next candidate rather than returning empty.
        logger.info(
            f"results.json at s3://{output_bucket}/{results_s3_key} parsed but "
            f"had no attributes; trying next candidate"
        )

    return {}


def _build_comparator_diff(runs_methods):
    """Diff per-attribute {comparator, threshold, source} across runs.

    Emits one row per attribute whose triple differs between at least two
    runs. Attributes present in only some runs are still emitted so the
    UI can flag schema-shape drift alongside comparator drift.

    Input: ``{test_run_id: {attribute_path: {comparator, threshold, source, why}}}``.
    Output: ``[{attribute, entries: {test_run_id: {...}}}]``, sorted by
    attribute path so the panel is stable across compares.
    """
    if not runs_methods or len(runs_methods) < 2:
        return []

    all_attrs = set()
    for methods in runs_methods.values():
        all_attrs.update(methods.keys())

    diff_rows = []
    for attr in sorted(all_attrs):
        entries = {
            run_id: methods.get(attr) for run_id, methods in runs_methods.items()
        }
        # Compare on the (comparator, threshold, source) signature that drives
        # the panel. ``why`` is informational (rendered in a tooltip) and can
        # vary in phrasing without implying a real difference — omit from the
        # diff decision.
        #
        # ``source`` is included ONLY when every entry has one. Pre-Stickler-
        # 1.0 ``results.json`` writes (STICKLER_RESULT_VERSION < 3.0) had no
        # ``inference_source`` field, so comparing an old run against a new
        # run would otherwise flag every attribute as changed on the source
        # axis alone — hiding real comparator drift and drowning the panel
        # in false rows during upgrade windows. Missing on one side, ignore
        # the axis; missing on all sides, ditto.
        sources = [(entry or {}).get("source") for entry in entries.values()]
        include_source = all(s is not None for s in sources)
        signatures = {
            run_id: (
                (entry or {}).get("comparator"),
                (entry or {}).get("threshold"),
                (entry or {}).get("source") if include_source else None,
            )
            for run_id, entry in entries.items()
        }
        if len(set(signatures.values())) > 1:
            diff_rows.append({"attribute": attr, "entries": entries})

    return diff_rows


# What a test results response costs at the limit that binds it: the dispatcher's
# own reply, whose ``body`` is the payload serialised by ``json.dumps`` (default
# separators) and which the Lambda runtime serialises again, escaping every quote
# in that string. That reply carries the 6 MB (6,291,456-byte) synchronous Lambda
# limit, and is larger than the resolver's reply to the dispatcher, so it is what is
# measured. A ``getTestRun`` reply is the whole result; a comparison's ``metrics``
# are measured, and its configuration differences and comparator diff, added after,
# come out of the larger reserve below.
_TEST_RUN_RESPONSE_BUDGET_BYTES = 6_000_000
_COMPARE_METRICS_BUDGET_BYTES = 5_200_000

#: What a response drops, run by run, largest first, when it is over its budget:
#: the two maps with one entry per field, then the per-document scores.
_COMPARE_SHEDDABLE_KEYS = ("fieldMetrics", "confidenceMetrics", "weightedOverallScores")

#: On each run of a comparison's ``metrics``: the parts of ``omittedDetail`` that
#: the comparison itself left out and that the run's ``getTestRun`` reply, and so its
#: results page, still carries. Absent when there are none.
_COMPARISON_OMITTED_KEY = "comparisonOmittedDetail"


class _WireEncoder(json.JSONEncoder):
    """The encoding the dispatcher applies (``api_adapter._DecimalEncoder``): an
    integral ``Decimal`` as an int, any other as a float."""

    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super().default(obj)


def _wire_size(value):
    """Bytes ``value`` occupies in the dispatcher's reply, as described above."""
    return len(json.dumps(json.dumps(value, cls=_WireEncoder)))


def _certain_fit_size(value, budget):
    """``value``'s compact size when it certainly fits ``budget``, else None.

    Escaping at most doubles a serialisation, so a compact size under half the
    budget needs no full measurement. Keeps the common ``getTestRun`` to one cheap
    pass."""
    size = _compact_size(value)
    return size if 2 * size + 2 <= budget else None


def _compact_size(value):
    return len(json.dumps(value, cls=DecimalEncoder, separators=(",", ":")))


def _fit_comparison_to_budget(results, budget, *, keep_config=False):
    """Drop detail from ``results`` until their reply fits ``budget``; returns the
    reply size (``_wire_size``), or the compact size when that is small enough to
    fit certainly.

    The drop is estimated from each map's own measured size, which for a map
    nested inside the list is a slight over-count of what removing it saves, so
    the final measurement is never above the estimate.

    For a comparison, each run's captured ``config`` is removed first and always:
    the comparison returns the differences between the configurations separately,
    and no reader of its ``metrics`` uses the copy, which is about 1.9 MB per run
    on a profile with one class per document. ``getTestRun`` passes
    ``keep_config`` only when its ``includeConfig`` argument asked for the
    configuration, which the results page does when it exports it. Then,
    while the runs are over ``budget``, the largest remaining map of each
    ``_COMPARE_SHEDDABLE_KEYS`` in turn is emptied and its name added to that
    run's ``omittedDetail``, so the reply names what it is missing instead of being
    one the Lambda cannot return. The data stays in the run's record. Mutates
    ``results``.
    """
    if not keep_config:
        for result in results:
            result.pop("config", None)
    certain = _certain_fit_size(results, budget)
    if certain is not None:
        return certain
    # Measured, then reduced by what each drop removes, then measured again, until
    # the measurement fits or nothing is left to drop: re-measuring the whole set
    # after every drop is several multi-megabyte serialisations inside the
    # dispatcher's time budget, and the estimate alone could stop short.
    size = _wire_size(results)
    while size > budget:
        sizes = {
            key: [_wire_size(r.get(key)) if r.get(key) else 0 for r in results]
            for key in _COMPARE_SHEDDABLE_KEYS
        }
        estimate, dropped = size, False
        for key in _COMPARE_SHEDDABLE_KEYS:
            while estimate > budget:
                index = max(range(len(results)), key=lambda i: sizes[key][i])
                if not sizes[key][index]:
                    break
                largest = results[index]
                empty = _detail_default(key)
                estimate -= sizes[key][index] - _wire_size(empty)
                sizes[key][index] = 0
                largest[key] = empty
                omitted = list(largest.get("omittedDetail") or [])
                if key not in omitted:
                    omitted.append(key)
                largest["omittedDetail"] = [
                    k for k in _CACHE_DETAIL_KEYS if k in omitted
                ]
                dropped = True
                logger.warning(
                    f"Test results response: dropped {key} of test run "
                    f"{largest.get('testRunId')} to keep the reply under {budget} bytes"
                )
        if not dropped:
            break
        size = _wire_size(results)
    if size > budget:
        logger.error(
            f"Test results response: {size} bytes after dropping per-field "
            f"detail, over the {budget}-byte budget"
        )
    return size


def _fit_test_run_reply(result, *, include_config=False):
    """Fit ``result`` to the ``getTestRun`` reply, which is what a run's results
    page reads. One response, bounded like a comparison; see
    ``_fit_comparison_to_budget``. Mutates ``result``.

    The reply carries the run's captured ``config`` only for ``includeConfig:
    true`` (#2701), and the results page loads without it, fetching it only for
    its export. So the default here, ``include_config=False``, removes ``config``
    before measuring, which is the reply the results page reads.

    ``compare_test_runs`` relies on this being exactly how ``getTestRun`` fits its
    reply: it calls it on a copy of each run whose detail it left out, and tells
    the comparison view the results page shows only the parts that survive. Any
    change to how ``getTestRun`` shapes or bounds its reply belongs in here, or the
    comparison's notice states something false about the results page (#2713)."""
    _fit_comparison_to_budget(
        [result], _TEST_RUN_RESPONSE_BUDGET_BYTES, keep_config=include_config
    )


def compare_test_runs(test_run_ids):
    """Compare multiple test runs"""
    logger.info(f"Comparing test runs: {test_run_ids}")

    if not test_run_ids or len(test_run_ids) < 2:
        logger.warning(
            f"Insufficient test runs for comparison: {len(test_run_ids) if test_run_ids else 0}"
        )
        return {"metrics": [], "configs": []}

    # Get results for each test run
    results = []
    configs = []
    runs_methods: dict = {}
    # Each run's ``config`` as ``get_test_results`` returned it. The prediction below
    # hands it to ``_fit_test_run_reply``, which drops it as the results page's own
    # ``getTestRun`` reply does (#2701, #2713). It cannot change the prediction
    # today: ``_fit_test_run_reply``'s default drops ``config`` before measuring.
    reply_configs: dict = {}

    # Fan out the sample-attribute-methods reads across runs in parallel.
    # Each call scans the tracking table and reads S3 — serial fanout would
    # add (N-1) x (scan+get_object) latency to every compare_test_runs
    # invocation. Bounded to the number of runs (typically 2-4). Isolated
    # from the sequential critical path so a slow probe on run A doesn't
    # block starting run B's probe.
    #
    # NOTE — deliberately NOT using ``with ThreadPoolExecutor(...) as pool``:
    # its ``__exit__`` calls ``shutdown(wait=True)``, which blocks the
    # caller on RUNNING futures. Per-future ``fut.result(timeout=)`` alone
    # cannot bound total elapsed time (``fut.cancel()`` is a no-op on
    # RUNNING futures), so a single hung probe could keep the whole
    # response past the 20s dispatcher ceiling. Explicit
    # ``shutdown(wait=False, cancel_futures=True)`` in ``finally`` releases
    # PENDING futures immediately; RUNNING futures keep executing on their
    # daemon-ish worker threads until Lambda reclaims them, but they no
    # longer block ``compare_test_runs`` from returning.
    #
    # Total wall-clock budget for the whole ``compare_test_runs`` call is
    # ~17s (leaves ~3s for the 20s dispatcher's response marshalling).
    # The budget is deadline-based, not per-step: the sequential
    # ``get_test_results`` + ``_get_test_run_config`` loop below can eat
    # several seconds of it on a mature stack, and the futures — which
    # are ALREADY RUNNING while that loop executes — need whatever
    # remains. ``fanout_deadline_seconds = remaining`` at the
    # ``futures_wait`` call keeps the total bounded even when prep is slow.
    _OVERALL_BUDGET_SECONDS = 17.0
    fanout_start = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=max(1, min(4, len(test_run_ids))))
    try:
        methods_futures = {
            trid: pool.submit(_load_sample_attribute_methods, trid)
            for trid in test_run_ids
        }

        for test_run_id in test_run_ids:
            logger.info(f"Getting results for test run: {test_run_id}")
            # One aborted run's unreadable count must not fail the comparison of
            # the others (the comparison view does not display aborted runs).
            test_result = get_test_results(
                test_run_id, unreadable_count_as_none=True
            )
            if test_result:
                logger.info(f"Found results for {test_run_id}: {test_result.keys()}")
                results.append(test_result)
                # ``get_test_results`` already read and migrated it; the
                # comparison's metrics do not carry it (_fit_comparison_to_budget).
                config = test_result.pop("config", None)
                reply_configs[test_run_id] = config
                if config is None:
                    config = _get_test_run_config(test_run_id)
                configs.append({"testRunId": test_run_id, "config": config})
            else:
                logger.warning(f"No results found for test run: {test_run_id}")

        # Remaining budget after the sequential prep loop. Anything not
        # done by the deadline is treated as an empty methods dict for
        # that run. The underlying ``s3_bounded`` (3s/4s) and
        # ``ddb_bounded`` (3s/5s) clients cap each probe at ~9s of
        # network time, so any budget >= 10s here comfortably covers a
        # well-behaved probe; the deadline exists to bound the
        # pathological hung case, not the healthy one.
        elapsed = time.monotonic() - fanout_start
        fanout_deadline_seconds = max(0.0, _OVERALL_BUDGET_SECONDS - elapsed)
        logger.info(
            "compare_test_runs fanout: %.2fs elapsed in prep, %.2fs remaining budget",
            elapsed,
            fanout_deadline_seconds,
        )
        done_futures, not_done = futures_wait(
            list(methods_futures.values()),
            timeout=fanout_deadline_seconds,
            return_when=ALL_COMPLETED,
        )
        for trid, fut in methods_futures.items():
            if fut in not_done:
                logger.warning(
                    f"Sample-attribute-methods read for {trid} exceeded "
                    f"the {fanout_deadline_seconds:.2f}s fanout deadline "
                    f"(overall {_OVERALL_BUDGET_SECONDS}s budget minus prep); "
                    f"Comparator diff will be empty for this run."
                )
                runs_methods[trid] = {}
                continue
            try:
                # timeout=0 — future is in ``done_futures`` so this returns
                # immediately with the result or a stored exception.
                runs_methods[trid] = fut.result(timeout=0)
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    f"Sample-attribute-methods read failed for {trid}: {e}. "
                    f"Comparator diff will be empty for this run."
                )
                runs_methods[trid] = {}
    finally:
        # ``cancel_futures=True`` cancels PENDING futures. RUNNING ones
        # keep running until they complete on their own, but ``wait=False``
        # means we don't block on them — they don't hold up the response.
        pool.shutdown(wait=False, cancel_futures=True)

    logger.info(f"Total results found: {len(results)}")

    if len(results) < 2:
        logger.warning(f"Insufficient results for comparison: {len(results)}")
        return {"metrics": [], "configs": []}

    # A run's ``omittedDetail`` names, together, the parts its record never stored,
    # the parts this comparison leaves out to fit its reply, and among those any its
    # own ``getTestRun`` reply leaves out as well. Only the parts that reply carries
    # are on the run's results page, so the comparison view is told which those are
    # (#2713). The fit replaces each map it drops rather than emptying it, so a
    # shallow copy taken before it still holds the run's detail.
    before_fit = [dict(r) for r in results]
    metrics_size = _fit_comparison_to_budget(results, _COMPARE_METRICS_BUDGET_BYTES)
    for result, original in zip(results, before_fit):
        stored_omitted = original.get(_CACHE_OMITTED_KEY) or []
        left_out = [
            key
            for key in result.get(_CACHE_OMITTED_KEY) or []
            if key not in stored_omitted
        ]
        if not left_out:
            continue
        reply = dict(original, config=reply_configs.get(result["testRunId"]))
        _fit_test_run_reply(reply)
        not_on_page = reply.get(_CACHE_OMITTED_KEY) or []
        on_page = [key for key in left_out if key not in not_on_page]
        if on_page:
            result[_COMPARISON_OMITTED_KEY] = on_page
    metrics_comparison = {result["testRunId"]: result for result in results}
    # Plant the comparator diff inside the metrics AWSJSON payload under a
    # ``_``-prefixed key so it rides on the response without a new GraphQL
    # field. Every UI consumer of ``metrics`` MUST filter ``_``-prefixed
    # keys before iterating — see ``src/ui/src/components/test-studio/
    # TestComparison.tsx`` for the shared helper. The convention is
    # UUIDs-only-in-values, so the guard below catches a future regression
    # (a run-id that starts with ``_`` would silently shadow the sentinel)
    # rather than letting it corrupt the compare view.
    #
    # Use an explicit runtime check, NOT ``assert`` — ``assert`` is stripped
    # under ``python -O`` / ``PYTHONOPTIMIZE=1``, so the invariant would
    # silently disappear on Lambda runtimes that use optimized bytecode.
    # If the collision hits, drop the sentinel rather than crash the whole
    # response: the panel simply won't render for that compare, but the
    # rest of ``metrics`` still reaches the UI.
    colliding_keys = [k for k in metrics_comparison if k.startswith("_")]
    if colliding_keys:
        logger.error(
            "compareTestRuns: test-run-id key(s) start with '_', which "
            "collides with the ``_comparator_diff`` sentinel — dropping the "
            "sentinel to avoid corrupting the response. Colliding: %s",
            colliding_keys,
        )
    else:
        metrics_comparison["_comparator_diff"] = _build_comparator_diff(runs_methods)
    configs_comparison = _build_config_comparison(configs)

    logger.info(
        f"Config comparison: {len(configs)} configuration(s), "
        f"{len(configs_comparison)} difference(s)"
    )

    comparison_result = {"metrics": metrics_comparison, "configs": configs_comparison}

    # Only the runs are fitted; the configuration differences and the comparator
    # diff are added after, out of the reserve between the two budgets. Measured
    # here so a reply over the limit says so in the log rather than only as the
    # dispatcher's "payload too large".
    reply_size = _wire_size(comparison_result)
    if reply_size > _TEST_RUN_RESPONSE_BUDGET_BYTES:
        logger.error(
            f"compareTestRuns: the assembled reply is {reply_size} bytes, over the "
            f"{_TEST_RUN_RESPONSE_BUDGET_BYTES}-byte budget, of which "
            f"{metrics_size} are the runs' metrics"
        )
    logger.info(
        f"Comparison result: {len(results)} run(s), {reply_size} bytes in the reply"
    )

    return comparison_result


def _format_datetime(dt_str):
    """Format datetime string for GraphQL AWSDateTime type"""
    if not dt_str:
        return None
    # Add Z suffix if not present
    return dt_str + "Z" if not dt_str.endswith("Z") else dt_str


def _count_completed_documents(table, test_run_id, files):
    """
    Count how many documents reached a settled, non-failed evaluation state.

    Counts the same ``_EVAL_STATUS_SETTLED`` set ``get_test_run_status`` counts
    as completed, so the "N of M completed" an aborted run reports agrees with
    the figure every other run reports. Matching only ``COMPLETED`` made this
    answer 0 for a run with no ground truth or with evaluation switched off,
    both of which that function counts as completed.

    Not an exact mirror of that function: it also requires ``ObjectStatus`` to be
    COMPLETED, and this reads the evaluation attribute alone (it always has). A
    document stamped ABORTED over an earlier settled evaluation status is
    therefore counted here and not there — which is the pre-existing behaviour,
    confined to the "N of M" figure an aborted run reports. It also has no
    captured-configuration fallback for a document carrying no status at all, so
    an aborted run that predates the ``DISABLED`` stamp and ran with evaluation
    off still reports 0 of N here, where the status loop reports N.

    Reads through the shared ``batch_get_items`` helper, which retries
    ``UnprocessedKeys`` with backoff and raises when keys remain. Any read that
    does not cover every document raises rather than returning a count: the
    caller persists this figure with ``CompletedFilesCounted`` set, which stops
    it ever being recounted, so a partial count would be permanent. Raising
    leaves the flag unset and the next request counts again.

    Args:
        table: DynamoDB table resource
        test_run_id: Test run identifier
        files: List of file names in the test run

    Returns:
        int: Number of documents whose evaluation settled without failing

    Raises:
        DynamoDBError: The documents could not all be read, including
            ``DynamoDBUnprocessedKeysError`` when retries are exhausted.
    """
    if not files:
        return 0

    keys = [
        {"PK": f"doc#{test_run_id}/{file_name}", "SK": "none"} for file_name in files
    ]
    items = DynamoDBClient(table_name=table.table_name).batch_get_items(keys)

    completed_count = 0
    for item in items:
        eval_status = item.get("EvaluationStatus")
        if (
            isinstance(eval_status, str)
            and eval_status.upper() in _EVAL_STATUS_SETTLED
        ):
            completed_count += 1
    return completed_count


def get_test_results(
    test_run_id, *, unreadable_count_as_none=False, include_config=True
):
    """Get detailed test results for a specific test run.

    With ``include_config`` false the result carries no ``config`` key and the
    run's captured configuration is not read: ``getTestRun`` returns it only when
    its ``includeConfig`` argument asks for it (#2701).

    For an aborted run whose completed-document count has not been taken yet,
    a count that cannot read every document raises by default, and nothing is
    saved. With ``unreadable_count_as_none`` the run is returned with
    ``completedFiles`` null instead, still unsaved, so a caller assembling
    several runs is not failed by one of them. Only ``DynamoDBError`` is
    degraded; any other error still propagates.
    """
    table = dynamodb.Table(os.environ["TRACKING_TABLE"])  # type: ignore[attr-defined]  # type: ignore[attr-defined]

    # Get test run metadata
    response = table.get_item(Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"})

    if "Item" not in response:
        raise ValueError(f"Test run {test_run_id} not found")

    metadata = response["Item"]
    current_status = metadata.get("Status")

    # Update status if not completed
    if current_status not in ["COMPLETE", "PARTIAL_COMPLETE", "ABORTED"]:
        status_result = get_test_run_status(test_run_id)
        if status_result:
            current_status = status_result["status"]
            # Refresh metadata after status update
            response = table.get_item(
                Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"}
            )
            if "Item" in response:
                metadata = response["Item"]

    # Raise error if status is still not complete
    if current_status not in ["COMPLETE", "PARTIAL_COMPLETE", "ABORTED"]:
        raise ValueError(
            f"Test run {test_run_id} is not complete. Current status: {current_status}"
        )

    # Check if cached results exist and are complete
    cached_metrics = metadata.get("testRunResult")
    if cached_metrics is not None:
        cached_metrics = _with_cached_detail(metadata, cached_metrics)
        logger.info(f"Retrieved cached metrics for test run: {test_run_id}")

        # Check if cached data is missing keys added by a later release (or was
        # written in a superseded shape) and needs re-aggregation.
        #
        # This is a presence check, so any key added here is by definition
        # absent from every cache written before that key existed — i.e. every
        # historical test run goes stale exactly once when a new key lands.
        # Re-aggregation therefore has to be *additive*: enqueue the recompute
        # and still serve the cached values we do have. Returning nothing
        # instead would resolve getTestRun to null (UI: "No test results
        # found") and silently drop the run from compareTestRuns, permanently
        # — nothing else re-enqueues a cache update for a run whose
        # testRunResult is present but stale.
        #
        # Convergence: handle_cache_update_request always writes every key in
        # metrics_to_cache (defaulting to {}), so one pass through the queue
        # satisfies this guard for good — no re-enqueue loop, even for runs
        # whose aggregation legitimately yields no graded metrics.
        cached_scores = cached_metrics.get("weightedOverallScores")
        if (
            "splitClassificationMetrics" not in cached_metrics
            or "confusionMatrix" not in cached_metrics
            or "fieldMetrics" not in cached_metrics
            or "gradedPacketMetrics" not in cached_metrics
            or "excludedDocumentCount" not in cached_metrics
            or "classificationErrors" not in cached_metrics
            or isinstance(cached_scores, list)
        ):
            logger.info(
                f"Cached metrics incomplete or outdated, queueing re-aggregation "
                f"for test run: {test_run_id} (serving cached values meanwhile)"
            )
            # Recompute off the request path. Aggregation re-reads every
            # document's results.json from S3 and can take minutes on a large
            # run — far longer than the API's read timeout — so doing it
            # inline here would turn a stale cache into a timed-out query.
            # Skip when one is already in flight, using the metadata in hand so
            # revisiting the page doesn't cost a rejected conditional write.
            if not _cache_update_recently_queued(metadata):
                _queue_cache_update(test_run_id)

        # For ABORTED status, count completed files on first call and persist to DB
        completed_files_count = metadata.get("CompletedFiles", 0)
        completed_files_counted = metadata.get("CompletedFilesCounted", False)

        # Only re-count if we haven't counted before (tracked by CompletedFilesCounted flag)
        if current_status == "ABORTED" and not completed_files_counted:
            files = metadata.get("Files", [])
            if files:
                # A count that cannot read every document is never persisted:
                # persisting sets CompletedFilesCounted, after which it is never
                # recounted, so a partial figure would be permanent.
                try:
                    completed_files_count = _count_completed_documents(
                        table, test_run_id, files
                    )
                except DynamoDBError as e:
                    if not unreadable_count_as_none:
                        raise
                    logger.warning(
                        f"Could not count completed documents for aborted test "
                        f"run {test_run_id}; returning no count: {e}"
                    )
                    completed_files_count = None

            if files and completed_files_count is not None:
                logger.info(
                    f"Counted {completed_files_count} completed documents for aborted test run {test_run_id}"
                )

                # Persist the count and flag to database
                try:
                    table.update_item(
                        Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"},
                        UpdateExpression="SET CompletedFiles = :completed_files, CompletedFilesCounted = :counted",
                        ExpressionAttributeValues={
                            ":completed_files": completed_files_count,
                            ":counted": True,
                        },
                    )
                    logger.info(
                        f"Updated CompletedFiles to {completed_files_count} and set CompletedFilesCounted=True for test run {test_run_id}"
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to update CompletedFiles for {test_run_id}: {str(e)}"
                    )

        # Use cached metrics but get dynamic fields from current metadata.
        # Keys absent from an older cache default to {} / 0, which every
        # consumer already treats as "no data for this panel".
        result = {
            "testRunId": test_run_id,
            "testSetId": metadata.get("TestSetId"),
            "testSetName": metadata.get("TestSetName"),
            "status": current_status,
            "filesCount": metadata.get("FilesCount", 0),
            "completedFiles": completed_files_count,
            "failedFiles": metadata.get("FailedFiles", 0),
            "overallAccuracy": cached_metrics.get("overallAccuracy"),
            "weightedOverallScores": cached_metrics.get("weightedOverallScores", {}),
            # Recomputed when absent, so runs cached before this field existed
            # return a value rather than null.
            "avgWeightedOverallScore": _resolve_avg_weighted_overall_score(
                cached_metrics.get("avgWeightedOverallScore"),
                cached_metrics.get("weightedOverallScores"),
            ),
            "averageConfidence": cached_metrics.get("averageConfidence"),
            "confidenceMetrics": cached_metrics.get("confidenceMetrics"),
            "accuracyBreakdown": cached_metrics.get("accuracyBreakdown", {}),
            "confusionMatrix": cached_metrics.get("confusionMatrix", {}),
            "fieldMetrics": cached_metrics.get("fieldMetrics", {}),
            "splitClassificationMetrics": cached_metrics.get(
                "splitClassificationMetrics", {}
            ),
            "gradedPacketMetrics": cached_metrics.get("gradedPacketMetrics", {}),
            "classificationErrors": cached_metrics.get("classificationErrors", {}),
            "excludedDocumentCount": cached_metrics.get("excludedDocumentCount", 0),
            # The detail keys a cache write dropped because the run's record
            # could not hold them even compressed (see _write_cached_metrics), so
            # the results page can say why those panels are empty (#2687).
            "omittedDetail": _omitted_detail(cached_metrics),
            "totalCost": cached_metrics.get("totalCost", 0),
            "costBreakdown": cached_metrics.get("costBreakdown", {}),
            "createdAt": _format_datetime(metadata.get("CreatedAt")),
            "completedAt": _format_datetime(metadata.get("CompletedAt")),
            "context": metadata.get("Context"),
            "isDraftLabeling": _is_draft_labeling_run(metadata),
            "evaluationDisabled": _ran_with_evaluation_disabled(metadata),
            "configVersion": metadata.get("ConfigVersion"),
            "configRevision": _as_int(metadata.get("ConfigRevision")),
            "testSetVersion": metadata.get("TestSetVersion"),
            "testSetDraftVersion": _as_int(metadata.get("TestSetDraftVersion")),
        }
        if include_config:
            result["config"] = _get_test_run_config(test_run_id)
        return result
    else:
        # No aggregate metrics have been cached yet. This happens when all
        # files finished processing but the evaluation aggregation step hasn't
        # written testRunResult (still running, or it timed out / failed on a
        # large run). Don't raise — that surfaces as an opaque error and the UI
        # spins on "Loading..." forever. Return a structured partial TestRun so
        # the UI can render the in-progress status instead.
        if current_status == "ABORTED":
            logger.info(
                f"Test run {test_run_id} aborted; aggregate metrics not yet available"
            )
        else:
            logger.info(
                f"Test run {test_run_id} processing complete; "
                "aggregate metrics not yet available (evaluation in progress)"
            )
            # Self-heal: re-enqueue the aggregation. Nothing else will — the
            # enqueue in get_test_run_status only fires on a status *transition*,
            # and the stale-cache re-enqueue above only fires when testRunResult
            # already exists. So a run that reached COMPLETE while its one
            # aggregation attempt failed used to stay metric-less forever, which
            # the UI renders as a permanent EVALUATING badge alongside a fully
            # processed file count (issue #619). Throttled, so repeat visits to
            # the results page don't stack up duplicate aggregations — checked
            # against the metadata already in hand to avoid a write per visit.
            if not _cache_update_recently_queued(metadata):
                _queue_cache_update(test_run_id)

        partial = {
            "testRunId": test_run_id,
            "testSetId": metadata.get("TestSetId"),
            "testSetName": metadata.get("TestSetName"),
            "status": current_status,
            "filesCount": metadata.get("FilesCount", 0),
            "completedFiles": metadata.get("CompletedFiles", 0),
            "failedFiles": metadata.get("FailedFiles", 0),
            "createdAt": _format_datetime(metadata.get("CreatedAt")),
            "completedAt": _format_datetime(metadata.get("CompletedAt")),
            "context": metadata.get("Context"),
            "isDraftLabeling": _is_draft_labeling_run(metadata),
            "evaluationDisabled": _ran_with_evaluation_disabled(metadata),
            "configVersion": metadata.get("ConfigVersion"),
            "configRevision": _as_int(metadata.get("ConfigRevision")),
            "testSetVersion": metadata.get("TestSetVersion"),
            "testSetDraftVersion": _as_int(metadata.get("TestSetDraftVersion")),
        }
        # The run captured its configuration when it started, so it can be
        # exported before its metrics are aggregated, as the cached branch allows.
        if include_config:
            partial["config"] = _get_test_run_config(test_run_id)
        return partial


# What ``_build_test_run_list`` and ``_display_status`` read from a run row, and
# nothing else. A row also holds the cached aggregate metrics (``testRunResult``,
# up to ~400 KB) and the captured configuration (``_compressed_config``), so 100
# full rows came to 12-17 MB and took longer than the dispatcher's 20 s (#2364).
#
# ``testRunResult`` is read only for whether it exists (``awaiting_metrics``), so
# three of its small keys stand in for it: a run with a cache returns a
# non-empty ``testRunResult``, a run without one returns none. Every cache ever
# stored has at least one of them. ``handle_cache_update_request`` always writes
# ``overallAccuracy`` and ``totalCost``. The first writers (October 2025) stored a
# whole results response, which has ``testRunId``, and one of those had neither
# of the other two. A field added to the list or to the status test has to be
# added here too, or it reads as absent.
_TEST_RUN_LIST_FIELDS = (
    "PK",
    "SK",
    "TestRunId",
    "TestSetId",
    "TestSetName",
    "Status",
    "FilesCount",
    "CompletedFiles",
    "FailedFiles",
    "CreatedAt",
    "CompletedAt",
    "Context",
    "Purpose",
    "ConfigVersion",
    "ConfigRevision",
    "TestSetVersion",
    "TestSetDraftVersion",
)
_TEST_RUN_LIST_PROJECTION = {
    # Every name is aliased: ``Status`` and ``Context`` are DynamoDB reserved words.
    "ProjectionExpression": ", ".join(
        [f"#f{i}" for i in range(len(_TEST_RUN_LIST_FIELDS))]
        + ["#tr.#oa", "#tr.#tc", "#tr.#id"]
    ),
    "ExpressionAttributeNames": {
        **{f"#f{i}": name for i, name in enumerate(_TEST_RUN_LIST_FIELDS)},
        "#tr": "testRunResult",
        "#oa": "overallAccuracy",
        "#tc": "totalCost",
        "#id": "testRunId",
    },
}


def _batch_get_test_run_items(keys, table_name, incomplete=None):
    """The list fields of up to 100 run rows, retrying ``UnprocessedKeys``.

    One chunk of ``_hydrate_test_runs``. ``keys`` are typed
    (``{"PK": {"S": ...}, "SK": {"S": ...}}``), as the low-level Query returns
    them, and the rows come back as plain values. ``UnprocessedKeys`` are
    re-issued with capped exponential backoff rather than dropped: a throttled
    chunk would otherwise list fewer runs than the range holds, silently.

    Reads only ``_TEST_RUN_LIST_PROJECTION``, not the full rows. Rows it could
    not read are noted in ``incomplete``; see ``get_test_runs``.
    """
    if not keys:
        return []
    if len(keys) > _HYDRATE_CHUNK_KEYS:
        # BatchGetItem hard limit — the caller chunks, but guard so a future
        # caller change is a loud AssertionError rather than a partial silent read.
        raise AssertionError(
            f"_batch_get_test_run_items called with {len(keys)} keys; "
            f"DynamoDB BatchGetItem caps at {_HYDRATE_CHUNK_KEYS} per call."
        )

    collected = []
    pending = {"Keys": keys, **_TEST_RUN_LIST_PROJECTION}
    for attempt in range(6):
        try:
            response = ddb_list.batch_get_item(RequestItems={table_name: pending})
        except Exception as exc:  # noqa: BLE001
            # Broadened from ``ClientError`` — ``ReadTimeoutError`` is a
            # ``BotoCoreError`` subclass and NOT a ``ClientError``, so a
            # transient network hiccup would otherwise 500 the entire
            # getTestRuns response instead of returning the partial list.
            # The list render must never fault on a subset failure —
            # matches the "swallow anything transient" contract in
            # ``_load_sample_attribute_methods``.
            logger.warning(
                f"BatchGetItem for {len(pending.get('Keys', []))} testrun "
                f"keys failed: {exc}. Returning partial results."
            )
            _note_incomplete(incomplete, "a chunk of rows could not be read")
            return [_deserialize_item(row) for row in collected]
        collected.extend(response.get("Responses", {}).get(table_name, []))
        unprocessed = response.get("UnprocessedKeys", {}).get(table_name)
        if not unprocessed or not unprocessed.get("Keys"):
            return [_deserialize_item(row) for row in collected]
        pending = {"Keys": unprocessed["Keys"], **_TEST_RUN_LIST_PROJECTION}
        # Skip the trailing sleep on the final attempt — the loop is about
        # to exit via range exhaustion anyway, so sleeping there just
        # burns latency on the getTestRuns critical path.
        if attempt < 5:
            time.sleep(min(0.05 * (2**attempt), 0.5))
    logger.warning(
        f"BatchGetItem still has {len(pending.get('Keys', []))} unprocessed "
        f"testrun keys after 6 attempts; dropping them from this list render"
    )
    _note_incomplete(incomplete, "rows were still unprocessed after every retry")
    return [_deserialize_item(row) for row in collected]


# The most runs ``getTestRuns`` returns: the newest this many in the requested
# range, so an ordinary range is listed whole. The number exists for the 6 MB a
# synchronous Lambda response may hold, which the list meets twice: as this
# function's answer to the HTTP API dispatcher, and inside the dispatcher's own
# response, which carries it again as an escaped string. A listed run is the
# ``_TEST_RUN_LIST_PROJECTION`` of its row, about 0.6 KB of JSON, and about
# 1.1 KB with every field at its longest (a 500-character context, 50-character
# names), so this many fit on both hops;
# ``test_get_test_runs_at_the_ceiling_fits_a_lambda_response`` measures it. A
# caller's ``maxItems`` is clamped to ``[1, this]``; omitted, it is this. The UI
# asks for this many and says so when a range reaches it, so keep
# ``TEST_RUNS_CEILING`` in ``src/ui/src/components/test-studio/testRunsCeiling.ts``
# equal: a UI test reads this line.
_GET_TEST_RUNS_CEILING = 5000

# Hydrating the keys. BatchGetItem takes at most 100 keys a call, so the ceiling
# is 50 calls; they run on ``_HYDRATE_WORKERS`` threads sharing ``ddb_list``,
# whose connection pool (botocore's default of 10) is larger than that.
_HYDRATE_CHUNK_KEYS = 100
_HYDRATE_WORKERS = 8

# One time budget for the whole of ``getTestRuns``, under the dispatcher's 20 s
# read timeout with room left to start, scope, build and serialise the list. It
# is a single deadline, set once in ``get_test_runs`` and passed to every step
# (the key query, the partition probe, the hydrate and the fallback scan), each
# of which spends only what is left of it: per-step budgets would sum past the
# dispatcher's 20 s when the key query is slow, and the caller would get an error
# instead of a partial list. A DynamoDB call in flight is not interrupted, so a
# step issues a call only when one ``_LIST_CALL_SECONDS`` call would return by
# the deadline; the first key page is the one call issued regardless, and the
# budget is at least that call plus the hydrate's floor. A step that stops early
# returns what it read, logs it and notes it for ``get_test_runs``, which marks
# the list incomplete.
_GET_TEST_RUNS_BUDGET_SECONDS = 12.0
# The part of that budget the key query leaves for reading the rows: it issues a
# page only when the page would return this long before the deadline, so the
# keys it found can still be hydrated. And however late the key query returns,
# the hydrate waits at least ``_HYDRATE_FLOOR_SECONDS``, so a slow key query lists
# the runs it found rather than none (#2364's symptom). So the list is read by
# ``max(budget, _LIST_CALL_SECONDS + floor)`` after it starts, and
# ``test_get_test_runs_worst_case_fits_under_the_dispatcher`` holds that under
# the dispatcher's 20 s.
_HYDRATE_RESERVE_SECONDS = 4.0
_HYDRATE_FLOOR_SECONDS = 2.0

# Why ``getTestRuns`` can still scan. ``TypeDateIndex`` lists a run once its row
# carries ``ItemType`` and ``InitialEventTime``. The test runner has written both
# on every run since the index was added (0.5.1); a run from before then gets
# them from the ``backfill_gsi_attributes`` state machine, which an upgrade starts
# and does not wait for, and whose trigger reports success even when it could not
# start it. So right after an upgrade from an earlier release the index can be
# unreadable (DynamoDB is still building it) or hold none of the stack's runs
# (the backfill has not reached them). In those two states, and only in them, the
# list is read by a scan; a range with no runs on a stack whose index holds any
# is an ordinary empty range and costs one more Query, not a scan.
#
# The ValidationException messages of an index that cannot be read yet, the same
# phrases ``list_documents_gsi_resolver`` matches (recorded there from live
# upgrades).
_TYPE_DATE_INDEX = "TypeDateIndex"
_INDEX_UNAVAILABLE_PHRASES = (
    "backfilling global secondary index",
    "does not have the specified index",
)


def _index_unavailable(error):
    """Whether a Query failed only because ``TypeDateIndex`` cannot be read yet."""
    details = error.response.get("Error", {}) if isinstance(error, ClientError) else {}
    if details.get("Code") != "ValidationException":
        return False
    message = str(details.get("Message", "")).lower()
    return _TYPE_DATE_INDEX.lower() in message and any(
        phrase in message for phrase in _INDEX_UNAVAILABLE_PHRASES
    )


# Errors a key query can fail with that say nothing about the index or the
# request: DynamoDB throttling or a server fault that outlasted the client's
# retry, or a connection that failed or timed out. ``getTestRuns`` lists from the
# scan after one of these on the first key page, as it did before the key query
# had its own client, rather than fail the list (#2364's symptom); after a later
# page it lists the keys it has and marks the list incomplete. Any other error,
# a malformed request above all, is raised.
_TRANSIENT_ERROR_CODES = frozenset(
    {
        "InternalServerError",
        "ProvisionedThroughputExceededException",
        "RequestLimitExceeded",
        "ServiceUnavailable",
        "ThrottlingException",
    }
)


def _is_transient(error):
    """Whether a DynamoDB call failed for a reason a later call may not meet."""
    if isinstance(error, (HTTPClientError, BotoConnectionError)):
        return True
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code") in _TRANSIENT_ERROR_CODES
    return False


def _deadline():
    """The monotonic time by which ``getTestRuns`` must have read its list."""
    return time.monotonic() + _GET_TEST_RUNS_BUDGET_SECONDS


def _call_fits(deadline):
    """Whether one ``ddb_list`` call issued now returns by ``deadline``."""
    return time.monotonic() + _LIST_CALL_SECONDS <= deadline


def _note_incomplete(incomplete, reason):
    """Record that a step left runs in the range out of the list."""
    if incomplete is not None:
        incomplete.append(reason)


def _query_test_run_keys(
    table_name, start_iso, end_iso, max_items, deadline=None, incomplete=None
):
    """Keys of the newest ``max_items`` runs in the range, newest first.

    Keys only, typed as BatchGetItem takes them, from the ``TypeDateIndex``
    partition of test runs, following ``LastEvaluatedKey`` until the range is
    exhausted, ``max_items`` are found, or another page would not return
    ``_HYDRATE_RESERVE_SECONDS`` before ``deadline`` (the keys found by then are
    returned, newest first, so the list is the newest part of the range, the rest
    of the budget reads them, and ``incomplete`` notes the runs left out). A
    transient error on a later page stops the paging the same way; on the first
    page every error is raised, for the caller to decide.
    """
    if deadline is None:
        deadline = _deadline()
    query_kwargs = {
        "TableName": table_name,
        "IndexName": _TYPE_DATE_INDEX,
        "KeyConditionExpression": "#type = :type AND #time BETWEEN :start AND :end",
        "ExpressionAttributeNames": {"#type": "ItemType", "#time": "InitialEventTime"},
        "ExpressionAttributeValues": {
            ":type": {"S": "testrun"},
            ":start": {"S": start_iso},
            ":end": {"S": end_iso},
        },
        "ScanIndexForward": False,  # Newest first
        "ProjectionExpression": "PK, SK",
        "Limit": max_items,
    }
    keys = []
    # A page also stops at 1 MB of index entries read, so it can come back short
    # of the Limit with a LastEvaluatedKey; keep reading, never past the cap.
    while len(keys) < max_items:
        try:
            response = ddb_list.query(**query_kwargs)
        except Exception as error:  # noqa: BLE001 — only a transient one is kept
            if not keys or not _is_transient(error):
                raise
            logger.warning(
                f"Listing test run keys failed after {len(keys)} were found "
                f"({error}); older runs in the range are left out of this list"
            )
            _note_incomplete(incomplete, "a later page of keys could not be read")
            break
        keys.extend(
            {"PK": item["PK"], "SK": item["SK"]} for item in response.get("Items", [])
        )
        if "LastEvaluatedKey" not in response:
            break
        if len(keys) < max_items and not _call_fits(
            deadline - _HYDRATE_RESERVE_SECONDS
        ):
            logger.warning(
                f"Listing test run keys stopped at the "
                f"{_GET_TEST_RUNS_BUDGET_SECONDS}s budget with {len(keys)} found; "
                f"older runs in the range are left out of this list"
            )
            _note_incomplete(incomplete, "older keys were not read")
            break
        query_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        query_kwargs["Limit"] = max_items - len(keys)
    return keys[:max_items]


def _index_holds_a_test_run(table_name):
    """Whether ``TypeDateIndex`` lists any test run at all, of any date."""
    response = ddb_list.query(
        TableName=table_name,
        IndexName=_TYPE_DATE_INDEX,
        KeyConditionExpression="#type = :type",
        ExpressionAttributeNames={"#type": "ItemType"},
        ExpressionAttributeValues={":type": {"S": "testrun"}},
        ProjectionExpression="PK",
        Limit=1,
    )
    return bool(response.get("Items"))


def _hydrate_test_runs(keys, table_name, deadline=None, incomplete=None):
    """The list fields of the rows ``keys`` name, in the order of ``keys``.

    Chunks of 100 keys run concurrently; each chunk retries its own
    ``UnprocessedKeys``. BatchGetItem answers in no particular order and the
    chunks finish in any order, so the rows are put back in the order of
    ``keys`` (newest first) before they are returned.

    Deliberately not ``with ThreadPoolExecutor(...)``: its ``__exit__`` waits for
    running futures, which would let one hung chunk hold the response past the
    dispatcher's 20 s. See ``compare_test_runs`` for the same pattern. A chunk
    still running at ``deadline`` (or after ``_HYDRATE_FLOOR_SECONDS``, if the
    key query returned later than that) is left out of the list, logged, and
    noted in ``incomplete``.
    """
    if deadline is None:
        deadline = _deadline()
    chunks = [
        keys[i : i + _HYDRATE_CHUNK_KEYS]
        for i in range(0, len(keys), _HYDRATE_CHUNK_KEYS)
    ]
    rows = []
    pool = ThreadPoolExecutor(max_workers=max(1, min(_HYDRATE_WORKERS, len(chunks))))
    try:
        futures = [
            pool.submit(_batch_get_test_run_items, chunk, table_name, incomplete)
            for chunk in chunks
        ]
        _, not_done = futures_wait(
            futures,
            timeout=max(_HYDRATE_FLOOR_SECONDS, deadline - time.monotonic()),
            return_when=ALL_COMPLETED,
        )
        for future in futures:
            if future in not_done:
                continue
            try:
                rows.extend(future.result(timeout=0))
            except Exception as exc:  # noqa: BLE001 — a chunk must not fail the list
                logger.warning(f"Reading a chunk of test runs failed: {exc}")
                _note_incomplete(incomplete, "a chunk of rows could not be read")
        if not_done:
            logger.warning(
                f"{len(not_done)} of {len(chunks)} chunks of test runs were still "
                f"being read at the {_GET_TEST_RUNS_BUDGET_SECONDS}s budget; they "
                f"are left out of this list"
            )
            _note_incomplete(incomplete, "chunks of rows were still being read")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    position = {(key["PK"]["S"], key["SK"]["S"]): i for i, key in enumerate(keys)}
    rows.sort(
        key=lambda row: position.get((row.get("PK"), row.get("SK")), len(position))
    )
    return rows


# The fallback scan reads the whole table, so it stops at the deadline and lists
# what it found rather than outlive the dispatcher's 20 s and keep reading after
# the caller has gone.
def _scan_test_runs(
    table_name, start_iso, end_iso, max_items, deadline=None, incomplete=None
):
    """The newest ``max_items`` runs created in the range, from a full-table scan.

    Only for the states described above ``_TYPE_DATE_INDEX``. Reads the list
    projection, pages until the table is read or the time budget is spent, then
    keeps the newest ``max_items``: a scan returns rows in key order, not by date,
    so stopping at the cap would keep arbitrary ones. Stopping at the budget is
    noted in ``incomplete``.
    """
    names = dict(_TEST_RUN_LIST_PROJECTION["ExpressionAttributeNames"])
    placeholder = {name: alias for alias, name in names.items()}
    scan_kwargs = {
        "TableName": table_name,
        **_TEST_RUN_LIST_PROJECTION,
        "FilterExpression": (
            f"begins_with({placeholder['PK']}, :pk) AND {placeholder['SK']} = :sk "
            f"AND {placeholder['CreatedAt']} BETWEEN :start AND :end"
        ),
        "ExpressionAttributeValues": {
            ":pk": {"S": "testrun#"},
            ":sk": {"S": "metadata"},
            ":start": {"S": start_iso},
            ":end": {"S": end_iso},
        },
    }
    if deadline is None:
        deadline = _deadline()
    rows = []
    while True:
        if not _call_fits(deadline):
            logger.warning(
                f"Fallback scan stopped at the {_GET_TEST_RUNS_BUDGET_SECONDS}s "
                f"budget with {len(rows)} test runs found; older ones may be missing"
            )
            _note_incomplete(incomplete, "the scan did not finish")
            break
        response = ddb_list.scan(**scan_kwargs)
        rows.extend(response.get("Items", []))
        if "LastEvaluatedKey" not in response:
            break
        scan_kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    items = [_deserialize_item(row) for row in rows]
    items.sort(key=lambda item: str(item.get("CreatedAt") or ""), reverse=True)
    logger.info(
        f"Fallback scan found {len(items)} test runs; returning at most {max_items}"
    )
    return items[:max_items]


def _query_test_runs_from_gsi(
    table_name, start_iso, end_iso, max_items, deadline=None, incomplete=None
):
    """The list fields of the newest ``max_items`` runs in the range.

    Finds the keys on ``TypeDateIndex`` and reads the rows' list fields with
    BatchGetItem (the index does not project ``Context``, ``ConfigVersion`` and
    the rest). Scans instead while the index cannot answer (see the comment
    above ``_TYPE_DATE_INDEX``) and after a transient error on the first key page
    (see ``_TRANSIENT_ERROR_CODES``). Every step spends from the one
    ``deadline``; see ``_GET_TEST_RUNS_BUDGET_SECONDS``.
    """
    if deadline is None:
        deadline = _deadline()
    try:
        keys = _query_test_run_keys(
            table_name, start_iso, end_iso, max_items, deadline, incomplete
        )
    except Exception as e:  # noqa: BLE001 — anything but the two cases is raised
        if _index_unavailable(e):
            reason = f"{_TYPE_DATE_INDEX} is not readable yet"
        elif _is_transient(e):
            reason = "the key query failed"
        else:
            raise
        logger.warning(f"{reason} ({e}); listing test runs from a scan")
        if not _call_fits(deadline):
            # No time left to scan: the list is what was read, which is nothing.
            _note_incomplete(incomplete, f"{reason}, with no time left to scan")
            return []
        return _scan_test_runs(
            table_name, start_iso, end_iso, max_items, deadline, incomplete
        )

    logger.info(f"GSI query returned {len(keys)} test run keys (cap {max_items})")
    if keys:
        items = _hydrate_test_runs(keys, table_name, deadline, incomplete)
        logger.info(f"BatchGetItem returned {len(items)} test run records")
        return items
    if not _call_fits(deadline):
        _note_incomplete(incomplete, "the index was not probed")
        return []
    try:
        if _index_holds_a_test_run(table_name):
            return []
    except Exception as e:  # noqa: BLE001 — only a transient one is kept
        if not _is_transient(e):
            raise
        # Inconclusive: the range may be empty, or the index may not hold the
        # stack's runs yet. Scan as for the latter, and say the list may be
        # partial, since the empty range it most likely is was not confirmed.
        logger.warning(
            f"Probing {_TYPE_DATE_INDEX} failed ({e}); listing test runs from a scan"
        )
        _note_incomplete(incomplete, "the index probe failed")
        return _scan_test_runs(
            table_name, start_iso, end_iso, max_items, deadline, incomplete
        )
    logger.info(
        f"{_TYPE_DATE_INDEX} holds no test run; listing test runs from a scan "
        f"in case the upgrade backfill has not reached them"
    )
    return _scan_test_runs(
        table_name, start_iso, end_iso, max_items, deadline, incomplete
    )


def _build_test_run_list(items, list_incomplete=False):
    """Build sorted test run list from raw DynamoDB items."""
    test_runs = []

    for item in items:
        # Show EVALUATING for completed tests without metrics, but keep ABORTED
        # as-is. Display only: unlike the two single-run resolvers, this does NOT
        # enqueue the missing aggregation, because one list render covers an
        # arbitrary number of runs and fanning out an enqueue per stuck row would
        # turn a page load into a burst of multi-minute Lambda invocations. The
        # per-row poll (getTestRunStatus) drives recovery instead, and the UI
        # renders TestRunnerStatus for every row — so a run visible here is
        # already being healed by the resolver that can afford to do it.
        display_status = _display_status(item, item.get("Status"))

        test_runs.append(
            {
                "testRunId": item["TestRunId"],
                "testSetId": item.get("TestSetId"),
                "testSetName": item.get("TestSetName"),
                "status": display_status,
                "filesCount": item.get("FilesCount", 0),
                "completedFiles": item.get("CompletedFiles", 0),
                "failedFiles": item.get("FailedFiles", 0),
                "createdAt": _format_datetime(item.get("CreatedAt")),
                "completedAt": _format_datetime(item.get("CompletedAt")),
                "context": item.get("Context"),
                "isDraftLabeling": _is_draft_labeling_run(item),
                "configVersion": item.get("ConfigVersion"),
                "configRevision": _as_int(item.get("ConfigRevision")),
                "testSetVersion": item.get("TestSetVersion"),
                "testSetDraftVersion": _as_int(item.get("TestSetDraftVersion")),
                "listIncomplete": list_incomplete,
            }
        )

    test_runs.sort(
        key=lambda r: r.get("createdAt") or "1970-01-01T00:00:00Z", reverse=True
    )
    return test_runs


def get_test_runs(start_iso, end_iso, max_items=None):
    """Every test run within a date range, newest first, up to the ceiling.

    ``max_items`` is a caller-driven cap, clamped to
    ``[1, _GET_TEST_RUNS_CEILING]``; ``None`` (or omitted) means the ceiling.

    When a step left runs in the range out (the budget ran out, or a read
    failed), every run in the list carries ``listIncomplete: true``, so the UI
    can say the list is partial; the response stays a list of runs. An empty
    partial list cannot carry it, and reads as an empty range.
    """
    deadline = _deadline()
    incomplete = []
    table_name = os.environ["TRACKING_TABLE"]

    if max_items is None:
        effective_max = _GET_TEST_RUNS_CEILING
    else:
        try:
            requested = int(max_items)
        except (TypeError, ValueError):
            requested = _GET_TEST_RUNS_CEILING
        effective_max = max(1, min(_GET_TEST_RUNS_CEILING, requested))

    logger.info(
        f"Fetching test runs between: {start_iso} and {end_iso} "
        f"(effective_max={effective_max})"
    )
    items = _query_test_runs_from_gsi(
        table_name, start_iso, end_iso, effective_max, deadline, incomplete
    )
    logger.info(f"Test runs found: {len(items)}")
    if incomplete:
        logger.warning(
            f"The list of test runs is incomplete: {'; '.join(sorted(set(incomplete)))}"
        )

    return _build_test_run_list(items, list_incomplete=bool(incomplete))


def _calculate_completed_at(test_run_id, files, table):
    """Calculate completedAt timestamp from document CompletionTime"""
    latest_completion_time = None

    for file_key in files:
        doc_response = table.get_item(
            Key={"PK": f"doc#{test_run_id}/{file_key}", "SK": "none"}
        )
        if "Item" in doc_response:
            doc_item = doc_response["Item"]
            completion_time = doc_item.get("CompletionTime")
            if completion_time:
                completion_time = completion_time.replace("+00:00", "Z")
                if (
                    not latest_completion_time
                    or completion_time > latest_completion_time
                ):
                    latest_completion_time = completion_time

    return latest_completion_time


def get_test_run_status(test_run_id):
    """Get lightweight status for specific test run - checks both document and evaluation status"""
    table = dynamodb.Table(os.environ["TRACKING_TABLE"])  # type: ignore[attr-defined]

    try:
        logger.info(f"Getting test run status for: {test_run_id}")

        # Get test run metadata
        response = table.get_item(
            Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"}
        )

        if "Item" not in response:
            logger.warning(f"Test run metadata not found for: {test_run_id}")
            return None

        item = response["Item"]
        files = item.get("Files", [])
        files_count = item.get("FilesCount", 0)
        logger.info(f"Test run {test_run_id}: Found {files_count} files")

        # If test run was manually aborted, return ABORTED status without recalculation
        stored_status = item.get("Status", "RUNNING")
        if stored_status == "ABORTED":
            logger.info(f"Test run {test_run_id} is ABORTED, returning stored status")
            return {
                "testRunId": test_run_id,
                "status": "ABORTED",
                "progress": 100,
                "completedFiles": item.get("CompletedFiles", 0),
                "filesCount": files_count,
                "evaluatingFiles": 0,
                "failedFiles": item.get("FailedFiles", 0),
            }

        # Derived by ``idp_common.testrun_status``, which is the single home
        # for this logic — see the note beside ``_EVAL_STATUS_SETTLED`` above.
        # Documents are fetched one at a time here because this runs on a user's
        # request for a single run; the sweeper batches, which is why the shared
        # function takes a loader rather than doing the reads itself.
        def _load_document(file_key):
            doc_response = table.get_item(
                Key={"PK": f"doc#{test_run_id}/{file_key}", "SK": "none"}
            )
            if "Item" not in doc_response:
                logger.warning(f"Document not found: doc#{test_run_id}/{file_key}")
                return None
            return doc_response["Item"]

        tally = trs.tally_documents(files, _load_document, item)
        completed_files = tally.completed
        evaluating_files = tally.evaluating
        queued_files = tally.queued

        # Set by copier, never updated.
        baseline_failed_files = item.get("BaselineFailedFiles", 0)
        total_failed_files = trs.total_failed_files(tally, baseline_failed_files)

        logger.info(
            f"Test run {test_run_id} counts: completed={completed_files}, "
            f"processing_failed={tally.failed}, "
            f"baseline_failed={baseline_failed_files}, "
            f"total_failed={total_failed_files}, evaluating={evaluating_files}, "
            f"queued={queued_files}, total={files_count}"
        )

        overall_status = trs.derive_overall_status(
            tally, files_count, baseline_failed_files, item.get("Status", "RUNNING")
        )

        # Auto-update database metadata if calculated status differs from stored status
        stored_status = item.get("Status", "RUNNING")
        if overall_status != stored_status:
            # Calculate completedAt from document completion times if status is complete
            calculated_completed_at = item.get("CompletedAt")
            if (
                overall_status in ["COMPLETE", "PARTIAL_COMPLETE"]
                and not calculated_completed_at
            ):
                calculated_completed_at = _calculate_completed_at(
                    test_run_id, files, table
                )

            logger.info(
                f"Auto-updating test run {test_run_id} status from {stored_status} to {overall_status}"
            )
            try:
                table.update_item(
                    Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"},
                    UpdateExpression="SET #status = :status, #completedAt = :completedAt, CompletedFiles = :completedFiles, FailedFiles = :failedFiles",
                    ExpressionAttributeNames={
                        "#status": "Status",
                        "#completedAt": "CompletedAt",
                    },
                    ExpressionAttributeValues={
                        ":status": overall_status,
                        ":completedAt": calculated_completed_at,
                        ":completedFiles": completed_files,
                        ":failedFiles": total_failed_files,
                    },
                )
                logger.info(
                    f"Successfully updated test run {test_run_id} status to {overall_status}"
                )

                # Queue metric calculation for completed test runs
                if _awaiting_metrics(item, overall_status):
                    _queue_cache_update(test_run_id)

            except Exception as e:
                logger.error(
                    f"Failed to auto-update test run {test_run_id} status: {e}"
                )

        # Report EVALUATING to caller until cached metrics are available
        display_status = _display_status(item, overall_status)
        if _awaiting_metrics(item, overall_status):
            # Self-heal when the status did NOT change on this call — i.e. the
            # transition enqueue above didn't fire, because the run reached its
            # terminal status on an earlier call whose aggregation then failed.
            # Without this the run reports EVALUATING forever while showing every
            # file processed and zero evaluating (issue #619).
            #
            # The UI polls this resolver every 5 seconds per in-progress run, so
            # the throttle window is read from the item already in hand rather
            # than by attempting the conditional write on every poll — the write
            # would be rejected almost every time, and a rejected conditional
            # write still costs write capacity. _queue_cache_update re-checks
            # atomically, so this shortcut can only skip work, never duplicate it.
            if overall_status == stored_status and not _cache_update_recently_queued(
                item
            ):
                _queue_cache_update(test_run_id)

        progress = (
            ((completed_files + total_failed_files) / files_count * 100)
            if files_count > 0
            else 0
        )

        result = {
            "testRunId": test_run_id,
            "status": display_status,
            "filesCount": files_count,
            "completedFiles": completed_files,
            "failedFiles": total_failed_files,
            "evaluatingFiles": evaluating_files,
            "progress": progress,
        }

        logger.info(f"Test run {test_run_id} final result: {result}")
        return result

    except Exception as e:
        logger.error(f"Error getting test run status for {test_run_id}: {e}")
        return None


def _athena_supplements(test_run_id):
    """Fetch the Athena-only extras that supplement a successful Stickler run.

    Returns ``(evaluation_metrics, cost_data)``, each degrading to its documented
    "no data" shape if Athena is unavailable, the reporting tables haven't been
    created yet, or the query fails for any other reason.

    Deliberately swallows every exception. These two values are *additive* —
    split-classification metrics and cost — on top of accuracy/confidence
    metrics that Stickler has already computed successfully. Letting an Athena
    error escape here is what caused issue #619: a run whose Stickler
    aggregation produced perfectly good numbers ended up caching nothing at all,
    which left the UI reporting EVALUATING forever.
    """
    try:
        evaluation_metrics = _get_evaluation_metrics_from_athena(test_run_id)
    except Exception as e:
        logger.warning(
            f"Athena split-classification metrics unavailable for {test_run_id}; "
            f"continuing with Stickler metrics only: {e}"
        )
        evaluation_metrics = {}

    try:
        cost_data = _get_cost_data_from_athena(test_run_id)
    except Exception as e:
        logger.warning(
            f"Athena cost data unavailable for {test_run_id}; reporting zero cost: {e}"
        )
        cost_data = {"total_cost": 0, "cost_breakdown": {}}

    return evaluation_metrics, cost_data


_FIELDS_ATHENA_CANNOT_SUPPLY = (
    "graded_packet_metrics",
    "classification_errors",
    "excluded_document_count",
)


def _fields_athena_cannot_supply(aggregation_metrics):
    """The aggregation's results that the cache reads and Athena cannot compute.

    A run in which no section has an extractable schema, such as a
    classification-only run, produces no extraction comparisons, so the
    aggregation reports ``document_count`` 0 and the Athena fallback supplies
    only the split metrics and the cost: it averages confidence over attribute
    comparisons, and such a run writes none. The aggregation still measures the
    fields in ``_FIELDS_ATHENA_CANNOT_SUPPLY`` from each document's own
    evaluation, so they are carried over instead of being discarded with the
    rest of its answer.
    """
    return {
        key: aggregation_metrics[key]
        for key in _FIELDS_ATHENA_CANNOT_SUPPLY
        if key in aggregation_metrics
    }


def _aggregate_test_run_metrics(test_run_id):
    """Aggregate metrics using Stickler bulk evaluator (with Athena fallback)"""

    # Fetch config for MLflow logging (best-effort, don't block on failure)
    test_run_config = None
    try:
        test_run_config = _get_test_run_config(test_run_id)
    except Exception as e:
        logger.warning(f"Failed to fetch config for MLflow logging: {e}")

    # Try Stickler-based aggregation via Lambda function
    test_execution_aggregation_arn = os.environ.get(
        "TEST_EXECUTION_AGGREGATION_FUNCTION_ARN"
    )
    carried_over = {}

    if test_execution_aggregation_arn:
        try:
            # Invoke the test execution aggregation function
            response = lambda_client.invoke(
                FunctionName=test_execution_aggregation_arn,
                InvocationType="RequestResponse",
                Payload=json.dumps({"test_run_id": test_run_id}),
            )

            # Parse response
            payload = json.loads(response["Payload"].read())

            if payload.get("statusCode") == 200:
                stickler_metrics = json.loads(payload["body"])

                # If we got valid results, use them and get split metrics and confidence from Athena
                if stickler_metrics.get("document_count", 0) > 0:
                    logger.info(
                        f"Using Stickler aggregation for test run {test_run_id}"
                    )

                    # Get split metrics + cost from Athena. Best-effort: these
                    # only *supplement* the Stickler numbers, so a failure here
                    # must never discard them (issue #619).
                    athena_metrics, cost_data = _athena_supplements(test_run_id)

                    # Prefer Stickler confidence over Athena (Stickler v0.4.0+ has better calibration)
                    stickler_avg_confidence = stickler_metrics.get("average_confidence")
                    athena_avg_confidence = athena_metrics.get("average_confidence")

                    # Use Stickler confidence if available, fallback to Athena
                    avg_confidence = (
                        stickler_avg_confidence
                        if stickler_avg_confidence is not None
                        else athena_avg_confidence
                    )

                    # Merge Stickler metrics with Athena split metrics
                    merged_metrics = {
                        **stickler_metrics,
                        "average_confidence": avg_confidence,
                        "split_classification_metrics": athena_metrics.get(
                            "split_classification_metrics", {}
                        ),
                        "total_cost": cost_data.get("total_cost", 0),
                        "cost_breakdown": cost_data.get("cost_breakdown", {}),
                    }

                    logger.info(
                        f"Confidence source for {test_run_id}: "
                        f"{'Stickler' if stickler_avg_confidence is not None else 'Athena'} "
                        f"(value: {avg_confidence})"
                    )
                    _invoke_mlflow_logger(
                        test_run_id, merged_metrics, config=test_run_config
                    )
                    return merged_metrics
                else:
                    carried_over = _fields_athena_cannot_supply(stickler_metrics)
                    logger.warning(
                        f"Test execution aggregation returned empty metrics (document_count=0) for {test_run_id}, falling back to Athena"
                    )
            else:
                logger.warning(f"Test execution aggregation returned error: {payload}")

        except Exception as e:
            logger.error(
                f"Test execution aggregation Lambda failed for {test_run_id}, falling back to Athena: {e}"
            )
    else:
        logger.info(
            "TEST_EXECUTION_AGGREGATION_FUNCTION_ARN not set, using Athena aggregation"
        )

    # Fallback to Athena-based aggregation
    logger.info(f"Using Athena aggregation for test run {test_run_id}")
    evaluation_metrics = _get_evaluation_metrics_from_athena(test_run_id)
    cost_data = _get_cost_data_from_athena(test_run_id)

    athena_result = {
        "overall_accuracy": evaluation_metrics.get("overall_accuracy"),
        "weighted_overall_scores": evaluation_metrics.get(
            "weighted_overall_scores", {}
        ),
        "avg_weighted_overall_score": _average_weighted_overall_score(
            evaluation_metrics.get("weighted_overall_scores")
        ),
        "average_confidence": evaluation_metrics.get("average_confidence"),
        "accuracy_breakdown": evaluation_metrics.get("accuracy_breakdown", {}),
        "split_classification_metrics": evaluation_metrics.get(
            "split_classification_metrics", {}
        ),
        "total_cost": cost_data.get("total_cost", 0),
        "cost_breakdown": cost_data.get("cost_breakdown", {}),
        **carried_over,
    }
    _invoke_mlflow_logger(test_run_id, athena_result, config=test_run_config)
    return athena_result


def _captured_config_of(item):
    """The configuration a run captured, whether stored compressed or inline."""
    return trs.captured_config_of(item)


def _get_test_run_config(test_run_id):
    """Get test run configuration from metadata record"""
    table = dynamodb.Table(os.environ["TRACKING_TABLE"])  # type: ignore[attr-defined]
    response = table.get_item(Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"})

    config = _captured_config_of(response.get("Item", {}))

    # Convert DynamoDB Decimal objects to regular Python types for JSON serialization
    def convert_decimals(obj):
        if isinstance(obj, dict):
            return {k: convert_decimals(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [convert_decimals(v) for v in obj]
        elif hasattr(obj, "__class__") and obj.__class__.__name__ == "Decimal":
            # Convert Decimal to float or int
            if obj % 1 == 0:
                return int(obj)
            else:
                return float(obj)
        else:
            return obj

    return _migrated_run_config(convert_decimals(config))


def _migrated_run_config(config):
    """The captured run config with its ``Config`` body in the current format.

    A run captured before a config-format change stores the old shape — a run
    from before 0.9 holds flat ``classification`` keys — so comparing it with a
    newer run would report every moved setting as ``<missing>`` on one side.
    Migrating on read normalises runs already stored; the stored item is not
    rewritten. A body that cannot be migrated is returned as captured.

    The result carries the resulting ``config_format_version``, including for a
    body captured without one. Stripping it instead would make the key a function
    of when the run was captured rather than of the configuration: the capture
    side (``test_runner._current_format``) always stamps, so a run captured from
    an unstamped configuration would read back stripped here while one captured
    once the strip was gone kept the stamp — two shapes for one configuration,
    and a difference reported on the one key that says nothing about how
    documents are processed.
    """
    if not isinstance(config, dict):
        return config
    body = config.get("Config")
    if not isinstance(body, dict) or not body:
        return config
    try:
        migrated = migrate_config(copy.deepcopy(body))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not migrate captured test run config: {e}")
        return config
    return {**config, "Config": migrated}


def _build_config_comparison(configs):
    """Build configuration differences - compare actual Config structure"""
    if not configs or len(configs) < 2:
        return None

    def get_nested_value(dictionary, path):
        """Get nested value from dictionary using dot notation path"""
        keys = path.split(".")
        current = dictionary
        for key in keys:
            if isinstance(current, dict) and key in current:
                current = current[key]
            elif isinstance(current, list) and key.isdigit():
                # Handle array index access
                index = int(key)
                if 0 <= index < len(current):
                    current = current[index]
                else:
                    return None
            else:
                return None
        return current

    def get_all_paths(dictionary, prefix=""):
        """Get all nested paths from dictionary"""
        paths = []
        ignored_fields = {
            "UpdatedAt",
            "Description",
            "CreatedAt",
            "IsActive",
            "Configuration",
            "version_name",
            "classes",
        }

        for key, value in dictionary.items():
            # Skip ignored metadata fields
            if key in ignored_fields:
                continue

            current_path = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                paths.extend(get_all_paths(value, current_path))
            elif isinstance(value, list):
                # Handle arrays by creating indexed paths for each element
                for i, item in enumerate(value):
                    item_path = f"{current_path}.{i}"
                    if isinstance(item, dict):
                        paths.extend(get_all_paths(item, item_path))
                    else:
                        paths.append(item_path)
            else:
                paths.append(current_path)
        return paths

    # Get all possible configuration paths from all configs
    all_paths = set()

    for config_item in configs:
        config = config_item["config"]
        actual_config = config.get("Config", {})
        all_paths.update(get_all_paths(actual_config))

    # Sort paths for consistent ordering with configuration UI
    sorted_paths = sorted(all_paths)

    differences = []
    for path in sorted_paths:
        values = {}
        has_differences = False
        first_value = None

        # Get values for each test run
        for config_item in configs:
            test_run_id = config_item["testRunId"]
            config = config_item["config"]
            actual_config = config.get("Config", {})

            value = get_nested_value(actual_config, path)

            # Always include the value, even if None (missing field)
            if value is None:
                str_value = "<missing>"
            elif isinstance(value, str):
                str_value = value.strip()
            else:
                str_value = str(value).strip()

            values[test_run_id] = str_value

            # Check for differences using normalized values
            if first_value is None:
                first_value = str_value
            elif first_value != str_value:
                has_differences = True

        # Include if there are differences (including missing vs present)
        if has_differences:
            differences.append({"setting": path, "values": values})

    return differences


def _execute_athena_query(query, database):
    """Execute Athena query and return results."""
    try:
        # Get query result location from environment
        result_location = os.environ.get("ATHENA_OUTPUT_LOCATION")

        # Start query execution
        response = athena.start_query_execution(
            QueryString=query,
            QueryExecutionContext={"Database": database},
            ResultConfiguration={"OutputLocation": result_location},
        )

        query_execution_id = response["QueryExecutionId"]

        # Wait for query to complete. Round-25: with the 2-day bounded
        # date window on the cost query (see _get_cost_data_from_athena),
        # queries complete in seconds. 60s poll timeout is generous.
        # (Round-24 briefly widened this to 180s to compensate for the
        # round-7 unbounded date filter; the date-filter revert makes
        # that unnecessary.)
        max_attempts = 30
        final_result = None
        for attempt in range(max_attempts):
            result = athena.get_query_execution(QueryExecutionId=query_execution_id)
            status = result["QueryExecution"]["Status"]["State"]

            if status == "SUCCEEDED":
                final_result = result
                break
            elif status in ["FAILED", "CANCELLED"]:
                error = result["QueryExecution"]["Status"].get(
                    "StateChangeReason", "Unknown error"
                )
                logger.error(f"Athena query failed: {error}")
                return []

            time.sleep(2)
        else:
            # Round-23 review fix (#1416): stop the orphan Athena query
            # before returning — otherwise it keeps scanning bytes and
            # billing indefinitely (up to the workgroup DML timeout,
            # typically 30 min for Athena engine v2/v3). Best-effort;
            # never raise from this fallback path.
            try:
                athena.stop_query_execution(QueryExecutionId=query_execution_id)
                logger.warning(
                    f"Athena query {query_execution_id} timed out after "
                    f"{max_attempts * 2} seconds — stop_query_execution issued."
                )
            except Exception as stop_err:
                logger.warning(
                    f"stop_query_execution({query_execution_id}) failed: {stop_err}"
                )
            return []

        # Round-21 review fix: emit the AthenaBytesScanned control-plane
        # cost metric so this resolver's Athena spend shows up in
        # ``control_plane_hourly`` under component=``test-results``.
        # Before this, the 149 daily invocations of this resolver ran
        # queries whose DataScannedInBytes was NEVER published to
        # CloudWatch — the rollup Lambda saw invocations+duration but
        # ``est_athena_cost=0``. Matches the pattern the analytics-agent
        # ``athena_tool.py`` uses (round-5 review fix wired it there).
        try:
            bytes_scanned = (
                (final_result or {})
                .get("QueryExecution", {})
                .get("Statistics", {})
                .get("DataScannedInBytes")
            )
            if bytes_scanned is not None:
                from idp_common.metrics import emit_control_plane_cost_metric

                emit_control_plane_cost_metric(
                    component="test-results",
                    athena_bytes=int(bytes_scanned),
                )
        except Exception as e:  # nosec — telemetry must not break the resolver
            # WARN, not silent, so a future packaging/import regression is
            # visible in the log instead of returning invisible zeros in
            # control_plane_hourly.
            logger.warning(f"Failed to emit test-results Athena cost metric: {e!r}")

        # Get query results
        results = []
        paginator = athena.get_paginator("get_query_results")

        for page in paginator.paginate(QueryExecutionId=query_execution_id):
            for row in page["ResultSet"]["Rows"][1:]:  # Skip header row
                row_data = {}
                for i, col in enumerate(
                    page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]
                ):
                    col_name = col["Name"]
                    value = row["Data"][i].get("VarCharValue")
                    if value is not None:
                        # Try to convert numeric values
                        try:
                            if "." in value:
                                row_data[col_name] = float(value)
                            else:
                                row_data[col_name] = int(value)
                        except ValueError:
                            row_data[col_name] = value
                    else:
                        row_data[col_name] = None
                results.append(row_data)

        return results

    except Exception as e:
        logger.error(f"Error executing Athena query: {e}")
        return []


# The most bytes of document ids one Athena statement may carry in its `IN (...)`
# list. Athena refuses a query string over 262,144 bytes; this leaves room for the
# rest of the statement. A run whose member list is longer is queried in several
# statements whose partial aggregates are combined (see `_member_id_chunks`).
_MEMBER_ID_LIST_MAX_BYTES = 200_000


def _test_run_member_document_ids(test_run_id):
    """The object keys of the documents this run submitted, from its own record.

    A run's results are read from its documents and nothing else. The documents are
    the ones the run's ``Files`` list names, each at ``<test_run_id>/<file>``: that
    list is written by the test runner and the copier, never by an upload, so a
    document someone else stored under the run's folder (or under any key that
    merely starts with the run id) is not one of them. Matching ``document_id`` by
    key prefix instead let such a document's usage and evaluation be folded into
    the run's reported figures.

    A read failure propagates, so the caller records nothing rather than figures
    computed over an unknown set of documents.
    """
    table = dynamodb.Table(os.environ["TRACKING_TABLE"])  # type: ignore[attr-defined]
    item = (
        table.get_item(
            Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"},
            ProjectionExpression="Files",
            ConsistentRead=True,
        ).get("Item")
        or {}
    )
    files = item.get("Files") or []
    return sorted({f"{test_run_id}/{name}" for name in files if name})


def _member_id_chunks(document_ids):
    """``document_ids`` as SQL ``IN`` lists, each inside the statement size budget.

    Every id is escaped with ``_sql_literal`` (the complete escape for a Trino
    single-quoted literal). Returns ``[]`` for no ids: a run with no documents has
    nothing to report, and ``IN ()`` is not valid SQL.
    """
    chunks, current, size = [], [], 0
    for document_id in document_ids:
        literal = f"'{_sql_literal(document_id, 'document_id')}'"
        if current and size + len(literal) + 2 > _MEMBER_ID_LIST_MAX_BYTES:
            chunks.append(", ".join(current))
            current, size = [], 0
        current.append(literal)
        size += len(literal) + 2
    if current:
        chunks.append(", ".join(current))
    return chunks


def _get_evaluation_metrics_from_athena(test_run_id):
    """Get split classification metrics and confidence from Athena"""
    database = os.environ.get("ATHENA_DATABASE")
    if not database:
        logger.warning("ATHENA_DATABASE environment variable not set")
        return {}

    # test_run_id lands in a string-literal context, so it is escaped (it may
    # legitimately contain spaces/parens/quotes from the test set name); the
    # database name is an identifier and keeps the strict allow-list.
    like_prefix = _sql_like_prefix(test_run_id, "test_run_id")
    _validate_sql_input(database, "database")

    # Only the run's own documents (see _test_run_member_document_ids). The LIKE
    # is kept as a cheap pre-filter; the IN list is what decides membership.
    chunks = _member_id_chunks(_test_run_member_document_ids(test_run_id))
    if not chunks:
        return {}

    # Get only split classification metrics from Athena
    # Other metrics (accuracy, precision, recall, etc.) come from Stickler aggregation
    totals = {
        "total_pages": 0,
        "total_splits": 0,
        "correctly_classified_pages": 0,
        "correctly_split_without_order": 0,
        "correctly_split_with_order": 0,
    }
    confidence_sum = 0.0
    confidence_count = 0
    found = False
    for members in chunks:
        query = f"""
        SELECT
            SUM(CAST(total_pages AS INT)) as total_pages,
            SUM(CAST(total_splits AS INT)) as total_splits,
            SUM(CAST(correctly_classified_pages AS INT)) as correctly_classified_pages,
            SUM(CAST(correctly_split_without_order AS INT)) as correctly_split_without_order,
            SUM(CAST(correctly_split_with_order AS INT)) as correctly_split_with_order
        FROM "{database}"."document_evaluations"
        WHERE document_id LIKE '{like_prefix}/%' ESCAPE '{_LIKE_ESCAPE}'
          AND document_id IN ({members})
        """  # nosec B608 - escaped by _sql_like_prefix() / _sql_literal() / _validate_sql_input()

        results = _execute_athena_query(query, database)
        if not results or not results[0]:
            continue
        found = True
        # Athena returns None for SUM() on empty result sets, so default to 0
        for name in totals:
            value = results[0].get(name)
            totals[name] += value if value is not None else 0

        # Confidence from attribute_evaluations. SUM and COUNT rather than AVG, so
        # the averages of several chunks combine exactly.
        confidence_query = f"""
        SELECT SUM(CAST(confidence AS DOUBLE)) as confidence_sum,
               COUNT(CAST(confidence AS DOUBLE)) as confidence_count
        FROM "{database}"."attribute_evaluations"
        WHERE document_id LIKE '{like_prefix}/%' ESCAPE '{_LIKE_ESCAPE}'
          AND document_id IN ({members})
          AND confidence IS NOT NULL AND confidence != ''
        """  # nosec B608 - escaped by _sql_like_prefix() / _sql_literal() / _validate_sql_input()

        confidence_results = _execute_athena_query(confidence_query, database)
        if confidence_results and confidence_results[0]:
            row = confidence_results[0]
            if row.get("confidence_sum") is not None and row.get("confidence_count"):
                confidence_sum += float(row["confidence_sum"])
                confidence_count += int(row["confidence_count"])

    if not found:
        return {}
    avg_confidence = confidence_sum / confidence_count if confidence_count else None
    total_pages = totals["total_pages"]
    total_splits = totals["total_splits"]
    correctly_classified_pages = totals["correctly_classified_pages"]
    correctly_split_without_order = totals["correctly_split_without_order"]
    correctly_split_with_order = totals["correctly_split_with_order"]

    page_level_accuracy = (
        correctly_classified_pages / total_pages if total_pages > 0 else None
    )
    split_accuracy_without_order = (
        correctly_split_without_order / total_splits if total_splits > 0 else None
    )
    split_accuracy_with_order = (
        correctly_split_with_order / total_splits if total_splits > 0 else None
    )

    return {
        "average_confidence": avg_confidence,
        "split_classification_metrics": {
            "page_level_accuracy": page_level_accuracy,
            "split_accuracy_without_order": split_accuracy_without_order,
            "split_accuracy_with_order": split_accuracy_with_order,
            "total_pages": total_pages,
            "total_splits": total_splits,
            "correctly_classified_pages": correctly_classified_pages,
            "correctly_split_without_order": correctly_split_without_order,
            "correctly_split_with_order": correctly_split_with_order,
        },
    }


# Hard ceiling on how many `metering` date partitions the cost query may span.
# The window is normally derived from the run's own lifecycle (see
# `_cost_query_date_filter`), so this only bites on a pathological run — one
# abandoned mid-flight, or whose `CompletedAt` is far in the future because of a
# clock problem. Without it, such a run would scan months of raw metering,
# re-triggering the HIVE_S3_THROTTLING / poll-timeout failure that emptied the
# UI's cost section before.
#
# Not exposed as a CFN parameter — it's a support escape hatch, settable on the
# deployed function without a stack update if a customer legitimately has runs
# spanning more than a week. Parsed defensively so a bad value degrades to the
# default instead of failing Lambda init for every request.
def _cost_query_max_partition_days():
    raw = os.environ.get("COST_QUERY_MAX_PARTITION_DAYS", "7")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning(
            f"COST_QUERY_MAX_PARTITION_DAYS={raw!r} is not an integer; "
            f"using the default of 7 date partitions"
        )
        return 7
    if value < 1:
        logger.warning(
            f"COST_QUERY_MAX_PARTITION_DAYS={value} is below the 1-day floor; using 1"
        )
        return 1
    return value


_COST_QUERY_MAX_PARTITION_DAYS = _cost_query_max_partition_days()


def _lookup_test_run_completed_at(test_run_id):
    """Return the run's `CompletedAt` (ISO string) or None.

    Single-key `get_item` on the run's metadata row. Best-effort: any failure
    returns None and the caller falls back to the fixed 2-day window.
    """
    try:
        table = dynamodb.Table(os.environ["TRACKING_TABLE"])  # type: ignore[attr-defined]
        item = table.get_item(
            Key={"PK": f"testrun#{test_run_id}", "SK": "metadata"},
            ProjectionExpression="CompletedAt",
        ).get("Item")
        value = (item or {}).get("CompletedAt")
        # Only a real ISO string is usable. Anything else (absent, None, or a
        # non-string left by a stubbed client in tests) falls back rather than
        # reaching the parser and logging a spurious warning.
        return value if isinstance(value, str) else None
    except Exception as e:
        logger.warning(
            f"Could not read CompletedAt for {test_run_id} ({e}); cost query "
            f"falls back to the fixed 2-day partition window"
        )
        return None


def _cost_query_date_filter(test_run_id, completed_at=None):
    """Build the `AND date IN (...)` partition filter for the cost query.

    The selective predicate on the cost query is `document_id LIKE '<run>/%'`;
    this filter exists only to bound how much of the `metering` lake Athena has
    to open. Getting it wrong in either direction has bitten us:

    - Too wide (an unbounded upper edge, round-7) scanned days of raw metering,
      hit `HIVE_S3_THROTTLING`, timed out the resolver's poll loop, and left
      Test Studio's "Estimated cost" section empty for every run.
    - Too narrow (a fixed `run_date`, `run_date+1`, round-25) is correct only
      while `metering.date` means *queue* time. Since the Phase-1 partitioning
      change it means **completion** time, so any run whose documents finish
      more than ~24h after the date embedded in its ID — HITL review, a
      throttled or very large batch — silently drops out of the total.

    So bound it by the run's actual lifecycle instead of guessing: from the
    run's start date (parsed from `test_run_id`) through the day its last
    document completed, plus one day. The `+1` covers a metering row written
    just after a `CompletionTime` that sat close to midnight UTC. For a run that
    completes the same day — the overwhelming majority — this yields exactly the
    same two partitions as before, so the common case costs nothing extra.

    Falls back to `run_date`, `run_date+1` when `CompletedAt` is missing or
    unparseable (a still-running run, or a row predating the attribute).

    Returns "" when `test_run_id` carries no parseable date, which leaves the
    query unpruned — pre-existing behavior, unchanged.
    """
    date_match = re.search(r"-(\d{4})(\d{2})(\d{2})-", test_run_id)
    if not date_match:
        return ""

    year, month, day = date_match.groups()
    run_date = datetime(int(year), int(month), int(day), tzinfo=timezone.utc)

    end_date = run_date + timedelta(days=1)
    reason = "no CompletedAt; fixed 2-day fallback window"
    if completed_at:
        try:
            parsed = datetime.fromisoformat(str(completed_at).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            # +1 day: a document completing at 23:58 has its metering row
            # written moments later, possibly in the next date partition.
            candidate = parsed.astimezone(timezone.utc).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=1)
            # A CompletedAt *before* the run's start date means the ID's date
            # and the tracking row disagree; trust the wider of the two rather
            # than emitting an empty range.
            end_date = max(end_date, candidate)
            reason = f"derived from CompletedAt={completed_at}"
        except (ValueError, TypeError) as e:
            logger.warning(
                f"Unparseable CompletedAt={completed_at!r} for {test_run_id} "
                f"({e}); using the fixed 2-day fallback window"
            )

    span_days = (end_date - run_date).days
    if span_days > _COST_QUERY_MAX_PARTITION_DAYS:
        end_date = run_date + timedelta(days=_COST_QUERY_MAX_PARTITION_DAYS)
        logger.warning(
            f"Cost query window for {test_run_id} clamped from {span_days} to "
            f"{_COST_QUERY_MAX_PARTITION_DAYS} date partitions "
            f"(COST_QUERY_MAX_PARTITION_DAYS). Documents completing after "
            f"{end_date.strftime('%Y-%m-%d')} are NOT counted in the reported "
            f"cost — it is an under-estimate for this run."
        )
        reason = f"clamped to {_COST_QUERY_MAX_PARTITION_DAYS} days"

    dates = []
    cursor = run_date
    while cursor <= end_date:
        dates.append(cursor.strftime("%Y-%m-%d"))
        cursor += timedelta(days=1)

    rendered = ", ".join(f"'{d}'" for d in dates)
    logger.info(
        f"Using date filter for cost query: date IN ({rendered}) — {reason}. "
        f"metering.date is COMPLETION time, so the window must reach the run's "
        f"last document completion, not just its start date."
    )
    return f"AND date IN ({rendered})"


def _get_cost_data_from_athena(test_run_id, completed_at=None):
    """Get cost data from Athena metering table.

    ``completed_at`` is the run's `CompletedAt` timestamp, used to size the
    partition window (see `_cost_query_date_filter`). Looked up from the
    tracking table when not supplied.
    """
    database = os.environ.get("ATHENA_DATABASE")
    if not database:
        logger.warning("ATHENA_DATABASE environment variable not set")
        return {"total_cost": 0, "cost_breakdown": {}}

    # See _get_evaluation_metrics_from_athena: literal context for test_run_id,
    # identifier context for the database name.
    like_prefix = _sql_like_prefix(test_run_id, "test_run_id")
    _validate_sql_input(database, "database")

    if completed_at is None:
        completed_at = _lookup_test_run_completed_at(test_run_id)
    date_filter = _cost_query_date_filter(test_run_id, completed_at)

    # Only the run's own documents (see _test_run_member_document_ids): a usage
    # record whose document merely sits under the run's folder is not the run's.
    chunks = _member_id_chunks(_test_run_member_document_ids(test_run_id))

    # Partial aggregates per (context, service_api, unit), combined across chunks.
    # unit_cost is averaged from its SUM and COUNT so several chunks combine into
    # exactly the AVG one statement would have returned.
    groups = {}
    for members in chunks:
        query = f"""
        SELECT
            context,
            service_api,
            unit,
            SUM(CAST(value AS DOUBLE)) as total_value,
            SUM(CAST(unit_cost AS DOUBLE)) as unit_cost_sum,
            COUNT(CAST(unit_cost AS DOUBLE)) as unit_cost_count,
            SUM(CAST(estimated_cost AS DOUBLE)) as total_estimated_cost
        FROM "{database}"."metering"
        WHERE document_id LIKE '{like_prefix}/%' ESCAPE '{_LIKE_ESCAPE}'
          AND document_id IN ({members})
        {date_filter}
        GROUP BY context, service_api, unit
        """  # nosec B608 - escaped by _sql_like_prefix() / _sql_literal() / _validate_sql_input()

        for row in _execute_athena_query(query, database) or []:
            entry = groups.setdefault(
                (row["context"], row["service_api"], row["unit"]),
                {"value": None, "unit_cost_sum": 0.0, "unit_cost_count": 0, "cost": 0},
            )
            if row.get("total_value") is not None:
                entry["value"] = (entry["value"] or 0) + row["total_value"]
            if row.get("unit_cost_sum") is not None and row.get("unit_cost_count"):
                entry["unit_cost_sum"] += float(row["unit_cost_sum"])
                entry["unit_cost_count"] += int(row["unit_cost_count"])
            if row.get("total_estimated_cost") is not None:
                entry["cost"] += row["total_estimated_cost"]

    if not groups:
        return {"total_cost": 0, "cost_breakdown": {}}

    cost_breakdown = {}
    total_cost = 0

    for (context, service_api, unit), entry in groups.items():
        estimated_cost = entry["cost"]
        unit_cost = (
            entry["unit_cost_sum"] / entry["unit_cost_count"]
            if entry["unit_cost_count"]
            else None
        )

        if context not in cost_breakdown:
            cost_breakdown[context] = {}

        key = f"{service_api}_{unit}"
        cost_breakdown[context][key] = {
            "unit": unit,
            "value": entry["value"],
            "unit_cost": unit_cost,
            "estimated_cost": estimated_cost,
        }

        total_cost += estimated_cost

    return {"total_cost": total_cost, "cost_breakdown": cost_breakdown}
