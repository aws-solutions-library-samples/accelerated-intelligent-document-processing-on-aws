# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Pipeline-hooks dispatcher Lambda.

Invoked by the host's Step Functions workflow at each pipeline extension
point (preprocessing, postOcr, postClassification, postExtraction,
postRuleValidation, postSummarization, postprocessing). Reads the active
configuration version from the host's ConfigurationTable and dispatches to
the hook Lambda(s) registered for that point.

Hooks are stored *inline in the active config version* — under each
section — so that activating a different config version atomically swaps
the hook set:

    Config#<version>
      preprocessing:            # standalone section — runs FIRST, before the
        enabled: true           # BDA/pipeline routing. A SINGLE inline hook:
        arn: <lambda-arn>       # arn/args/onError live directly on the section
        onError: fail           # (no list), so it reads cleanly in the config UI.
        args: [ { key, value }, ... ]   # generic key/value config for the hook
      ocr:
        postHook:               # post-step points keep a LIST of hooks
          - { featureId, arn, order, onError, enabled, args }
      classification:
        postHook: [ ... ]
      extraction:
        postHook: [ ... ]
      rule_validation:
        postHook: [ ... ]
      summarization:
        postHook: [ ... ]
      postprocessing:           # standalone section — runs LAST, after
        enabled: true           # evaluation. Same SINGLE flat-hook shape as
        arn: <lambda-arn>       # `preprocessing`, deliberately symmetrical.
        onError: continue
        args: [ { key, value }, ... ]

The dispatcher's return value includes a top-level `halt` flag (true if any
successful hook returned result.halt == true, at a point where halting is
meaningful — see _HALT_CAPABLE_POINTS) so the workflow's post-hook Choice can
short-circuit the execution via a stable JSONPath.

It ALSO always includes a top-level `document` — the document the next
workflow step should consume. A hook that wants to change the document for
downstream steps returns `{"updatedDocument": <doc>}`; the dispatcher
validates it, threads it into the next hook at the same point, and returns it
here. Hooks that return anything else (the historical, read-only contract) get
their input document echoed back verbatim, so the pipeline is byte-identical
to the pre-mutation behavior. The state machine copies this value into the
canonical path the next step reads via a small `Apply<Point>HookDocument`
Pass state (see statemachine/workflow.asl.json).

Failure policy (`onError`, per hook):
  - `continue` (default): the failure is recorded in `results` and the next hook
    at that point runs. The workflow proceeds.
  - `skip-remaining`: later hooks at that point are skipped. The workflow
    proceeds.
  - `fail`: the dispatcher raises :class:`hook_errors.HookFatalError`, which
    every hook state in statemachine/workflow.asl.json catches BY NAME — ahead
    of its `States.ALL` catcher — and routes to a terminal Fail state. That
    ordering is the whole mechanism: `States.ALL` matches this error too, and
    when it was listed first the fail policy was silently swallowed and the
    document was processed as though the hook had succeeded (#919).
  - anything else (a typo like `Fail`, or a policy name from a newer release):
    degraded to `continue`, but logged as a warning AND recorded as
    `onErrorInvalid` on that hook's result so it reaches the execution history.
    See :func:`_normalize_on_error` for why the degrade is not to `fail`.

NOTE this dispatcher is packaged boto3-only and reads the raw configuration
record straight out of DynamoDB, so it does NOT re-run `IDPConfig` validation.
The `Literal` on `PipelineHook.onError` stops a bad value being WRITTEN through
`IDPConfig`; it cannot retro-validate a record already in the table.

`onError: fail` also cannot gate at a hook point the active processing mode never
reaches: in Blueprint mode the state machine has no postOcr/postClassification/
postExtraction state, so the dispatcher is never invoked there at all (#982).
Because nothing runs at those points, nothing there can report the problem
either — so the `preprocessing` invocation, which happens ahead of the routing
Choice in BOTH modes, audits the whole registered hook set against
hook_point_reachability.py (generated from the state machine definition) and
returns any hook the chosen branch will not reach under `unreachableHooks`. That
key lands in `$.HookResults.preprocessing` and therefore in the execution
history, which is where an operator asking "did my gate run?" can find it.

Resolution rules:
  1. If the SFN input has `document.config_version`, use it.
  2. Else, scan the table for the row with IsActive=true.
  3. Else, fall back to `Config#default`.

Step 1 is the normal path: the queue processor pins `config_version` on every
document before starting the execution (see src/lambda/queue_processor), and
Document.compress() carries it in the lightweight wrapper specifically so this
dispatcher can honor it without decompressing. Steps 2-3 are a DEFENSIVE
fallback for the narrow cases that still arrive unpinned — a DynamoDB failure
during pinning, or a document queued by an older release. They are not dead
code, but reaching them is worth noticing, which is why step 3 logs at WARNING
and the returned payload always names the version actually used.

Returns immediately when the requested step has no `postHook` entries, keeping
the no-vertical-pack overhead at one DDB GetItem — two at `preprocessing`, which
re-reads the row for the unreachable-hook audit described above.

Routing tables at hook points: the profile's `routing.tables` with a `stage` of
`post_ocr`, `post_classification` or `post_rule_validation` run at that point as
built-in entries among its Lambda hooks, by `order` (lower first; on a tie the
Lambda hooks run first). The dispatcher does not evaluate a table: it invokes
the Review Routing function (`ROUTING_FUNCTION_ARN`) with the table id, the
stage, and the results of the hooks before it (those of this point, and the
earlier points' results the state machine passes as `hookResults`), so the
inputs, the engine and the decision record are the Review Routing step's.

The tables come from the configuration the run is processed with, as the Review
Routing function reads it: the revision the document is pinned to, resolved
against `default` (:func:`_routing_for_run`). The Lambda hooks come from the
profile head, as they always have: the feature platform registers a hook there
without cutting a revision, so a revision can lack a hook the head runs, and an
older revision can name a hook whose stack is gone.

A table entry fails closed: one that cannot be evaluated raises HookFatalError,
whatever the hooks around it declare, and a policy check counts it as a gate.
A table that answers `rerun` ends the point there: later entries do not run,
and the result carries `routing` (the decision, the document and the `rerun`
request), which the state machine's Check<Point>Routing Choice reads to end
the run as the Review Routing step's `rerun` does. A table that answers
`continue` returns the document with the call's usage on it, which becomes the
document the later entries and the next step see, as a hook's `updatedDocument`
does (`_table_document`). After an `override` outcome it also carries the
settings of the steps still to run (`config_overrides`), the result records the
keys it changed, and a document the dispatcher refuses then stops the document.
A table's answer is the only entry whose document may change the run's
overrides: a Lambda hook's has them held (`_hold_run_overrides`). A point with
no enabled table invokes nothing new.
"""

from __future__ import annotations

import base64
import copy
import gzip
import json
import logging
import os
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.exceptions import ClientError
from hook_errors import HookConfigUnreadable, HookFatalError
from hook_point_reachability import unreachable_hook_points
from review_results import event_fields_or_error as review_result_fields_or_error

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_CONFIG_TABLE = os.environ.get("CONFIGURATION_TABLE_NAME", "")
_TRACKING_TABLE = os.environ.get("TRACKING_TABLE", "")
# Needed only to spill a hook-returned INLINE document dict to S3 in the same
# compressed-wrapper shape the step Lambdas use. Hooks that write the document
# themselves and return a compressed reference need nothing here.
_WORKING_BUCKET = os.environ.get("WORKING_BUCKET", "")
# The review table, read for the results a run after a questionnaire review
# carries references to (review_results.py). Empty on a stack with no queues.
_HITL_TABLE = os.environ.get("HITL_TABLE_NAME", "")
# The Review Routing function, invoked for each routing table at a hook point.
_ROUTING_FUNCTION_ARN = os.environ.get("ROUTING_FUNCTION_ARN", "")
# Where the revision bodies are: the routing tables of a document pinned to a
# revision other than its profile's published one are read from there.
_CONFIG_BUCKET = os.environ.get("CONFIGURATION_BUCKET", "")
# idp_common.config.revisions.REVISION_S3_PREFIX and the profile names it puts in
# a key, restated: this package is boto3-only.
_REVISION_PREFIX = "config_revisions"
_SAFE_PROFILE_RE = re.compile(r"^[a-zA-Z0-9._-]+$")

# The key a hook sets to hand a modified document to the next workflow step.
# Deliberately NOT "document": no existing hook returns `updatedDocument`, so a
# read-only hook that happens to echo its input under "document" cannot
# accidentally start mutating the pipeline.
_UPDATED_DOC_KEY = "updatedDocument"

# The identity a hook result is held to, beside `id` (`document_id` on a
# compressed wrapper): where the input is read from, where the outputs go, the
# execution the tracking row names, and the test set and submission source that
# decide which document list the row appears in. Equal to
# idp_common.models.DOCUMENT_IDENTITY_FIELDS, which this function does not import
# (see the module docstring); a test asserts the two stay equal.
#
# These are held on the BODY a later step loads, not only on the wrapper this
# dispatcher returns: a compressed reference points at a body the hook stored
# itself, so its wrapper alone proves nothing (see _check_update_identity).
_DOCUMENT_IDENTITY_FIELDS = (
    "input_bucket",
    "input_key",
    "output_bucket",
    "workflow_execution_arn",
    "test_set_id",
    "submission_source",
)

# Identity fields a hook may never change. Rewriting these mid-pipeline would
# corrupt the tracking-table row and the output S3 prefixes (both keyed off the
# document id / input key). A hook that needs a DIFFERENT document should spawn
# one and `halt` (the pattern the PII preprocessing hook uses) rather than
# swapping identity underneath the running execution.
_IMMUTABLE_DOC_FIELDS = (
    "id",
    "document_id",
    "input_bucket",
    "input_key",
    "output_bucket",
)

# The configuration profile a run processes under, and the revision of it pinned
# at queue time. A hook that changes either has it restored rather than refused
# (see _hold_config_pin), because its real intent is the content change.
_CONFIG_PIN_FIELDS = ("config_version", "config_revision")

# The settings a routing rule changed for the run (a run_from action's overrides),
# which decide the configuration of the steps still to run just as the pin does. A
# hook that changes, drops or adds them has the inbound value restored (see
# _hold_run_overrides). They live in the document body and, written by
# Document.compress, in the wrapper, which decompress takes them from.
_RUN_OVERRIDES_FIELD = "config_overrides"

# Ceiling on an inline document dict returned by a hook, before compression.
# Lambda's own 6MB synchronous response limit is the real gate; this bounds the
# JSON we will re-serialize and PutObject.
_MAX_INLINE_DOC_BYTES = 5 * 1024 * 1024

# Workflow CONTROL fields that ride on the document payload but are NOT part of
# the Document model — the queue processor injects them from the resolved config
# (see src/lambda/queue_processor/index.py) purely so the state machine can read
# them via JSONPath:
#
#   $.document.use_bda          -> CheckProcessingMode Choice
#   $.document.bda_project_arn  -> InvokeDataAutomationStep Parameters
#
# and the same values under their names since the rename (use_aws_blueprints,
# blueprint_project_arn), which the state machine reads from the next release.
#
# Because they are not Document fields, a hook doing the natural
# load -> mutate -> return round-trip through idp_common drops them. Losing
# the routing flag makes CheckProcessingMode fail the execution outright
# ("Invalid path '$.document.use_bda'"), so the dispatcher carries them forward
# from the inbound payload onto any hook-returned document. A hook that
# deliberately sets one keeps its value; only absent keys are back-filled.
_CONTROL_FIELDS = (
    "use_aws_blueprints",
    "blueprint_project_arn",
    "use_bda",
    "bda_project_arn",
)

# S3 key prefix for compressed document state, matching what the step Lambdas
# use (idp_common.models.Document.compress) and what the dispatcher's IAM policy
# grants s3:PutObject on. Both the keys we write and the URIs we accept from a
# hook are constrained to it.
_COMPRESSED_DOC_PREFIX = "compressed_documents/"

# Fields the STATE MACHINE reads straight off the document payload via JSONPath:
#
#   $.document.num_pages                        -> CheckExistingBdaData Choice
#   $.document.status                           -> (BDA branch)
#   $.ClassificationResult.document.sections    -> SelectAllSections (the section
#                                                  ids ProcessSections iterates)
#
# The dispatcher's own inline path always emits them, as does idp_common's
# Document.compress(), but a hand-rolled compressed reference need not. An
# absent one is not a hook error the workflow can survive — an unresolvable
# Parameters/Choice path fails the execution with States.Runtime — so they are
# back-filled from the previous document rather than left missing.
_REQUIRED_WRAPPER_FIELDS = ("num_pages", "status", "sections")

# Map hook point -> config section under the active config version.
#
# `preprocessing` and `postprocessing` are standalone top-level sections (NOT
# nested under a processing step), and each holds a SINGLE FLAT hook rather than
# a list (see _FLAT_HOOK_POINTS):
#
#   preprocessing  — the first step of a run from the beginning, before the
#                    BDA/pipeline choice, so it fires in both processing modes
#                    and even when OCR is disabled. Operates on the source
#                    document. A run whose plan starts at a later step does not
#                    pass it.
#   postprocessing — runs LAST, after evaluation and before the workflow's
#                    terminal state, on the shared tail so it too fires in both
#                    processing modes. Operates on the finished document, and a
#                    mutation there reaches the persisted DynamoDB row, the
#                    reporting/Athena rows, and the UI.
#
# Every other point is a POST-STEP point whose hooks live in a
# `<section>.postHook` LIST.
_HOOK_TO_STEP = {
    "preprocessing": "preprocessing",
    "postOcr": "ocr",
    "postClassification": "classification",
    "postExtraction": "extraction",
    # postAssessment removed in v0.6 — confidence assessment is folded into
    # extraction, so its post-step hook point no longer exists.
    "postRuleValidation": "rule_validation",
    "postSummarization": "summarization",
    "postprocessing": "postprocessing",
}

# Points whose config section IS the hook: `arn`/`args`/`onError`/`enabled` live
# directly on the section, with no list. Membership is explicit rather than
# derived from the point name — `postprocessing` is flat but starts with "post",
# so the old `startswith("pre")` heuristic would have looked for a
# `postprocessing.postHook` list that does not exist.
_FLAT_HOOK_POINTS = frozenset({"preprocessing", "postprocessing"})

# Points where a hook's `halt` request means something. `preprocessing` halts
# before any processing happens (the PII-redaction "spawned a redacted copy"
# pattern). At `postprocessing` the document is already finished and there is
# nothing downstream to skip, so a `halt` there is reported and ignored rather
# than silently appearing to do something.
_HALT_CAPABLE_POINTS = frozenset({"preprocessing"})


def _is_flat_hook_point(point: str) -> bool:
    """True when the point's config section is itself a single hook (no list)."""
    return point in _FLAT_HOOK_POINTS


# The routing-table stage of each point where tables run among the Lambda hooks
# (idp_common.config.routing_models.HOOK_STAGES, restated: this package is
# boto3-only). `postExtraction` is absent on purpose: its hooks run once per
# section, and a table there runs once per document after the section map, in a
# state of its own.
_HOOK_TO_STAGE = {
    "postOcr": "post_ocr",
    "postClassification": "post_classification",
    "postRuleValidation": "post_rule_validation",
}

# The `kind` of a routing-table entry in a point's list; Lambda hooks have none.
_TABLE_ENTRY = "routing_table"
# The kinds of dispatch entry whose document may change the run's overrides on
# purpose: a routing table's answer (_table_document). Every Lambda hook's document
# is held (_hold_run_overrides).
_OVERRIDES_EXEMPT_KINDS = frozenset({_TABLE_ENTRY})
# A table's place when it names no `order`, as for a hook.
_DEFAULT_ORDER = 100

# The points whose hook results a table can read, in run order
# (idp_common.review_queues.hook_results.HOOK_POINT_ORDER, restated).
_RESULT_POINTS = ("preprocessing", "postOcr", "postClassification", "postRuleValidation")

# Errors of a routing-table invocation worth another attempt: the Review Routing
# function re-raises a transient cause under `TransientError`, and an invoke that
# did not complete (throttled, a service fault) raises in the client. Anything
# else is an answer, and a table that cannot be evaluated fails closed.
#
# The schedule is PostExtractionRoutingStep's in statemachine/workflow.asl.json (its
# transient_retry_limit of 5 tries more, waiting 10 s and then 2.5 times longer each
# time, about 11 minutes), so a table at a hook point is not given up on sooner than one after the section
# map. The dispatcher waits between attempts itself rather than raising for the
# hook state to retry: a state retry would run the point's Lambda hooks again,
# and they are not guaranteed idempotent. So the dispatcher's own 15 minutes bound
# it, and it stops waiting once a wait would leave less than the reserve.
# patterns/unified/tests/test_workflow_transient_retry.py holds the two equal.
_TABLE_RETRIES = 5
_TABLE_ATTEMPTS = 1 + _TABLE_RETRIES
_TABLE_RETRY_SECONDS = 10.0
_TABLE_RETRY_BACKOFF = 2.5
_TABLE_RETRY_RESERVE_SECONDS = 60.0
_TRANSIENT_TABLE_ERRORS = frozenset({"TransientError"})
# How the codes of the invoke errors that every try repeats start.
_REFUSED_INVOKE_CODES = ("AccessDenied", "KMS", "Invalid", "RequestTooLarge")
# The table was evaluated, and the document cannot follow its outcome: a refused
# run_from, or a review queue (idp_common.review_queues.routing_step.
# RoutingOutcomeRefused, by the name the function's error carries).
_REFUSED_TABLE_ERRORS = frozenset({"RoutingOutcomeRefused"})
# The function errors whose reason the Review Routing function put on the
# document's tracking row itself (routing_step.record_table_failure). For any
# other failure of a table the dispatcher puts it there (_record_table_failure).
_RECORDED_TABLE_ERRORS = frozenset({"RoutingTableError"}) | _REFUSED_TABLE_ERRORS
# routing_step.TABLE_FAILED_ISSUE, restated: the processing issue's code.
_TABLE_FAILED_ISSUE = "routing_table_failed"


_CONFIG_METADATA_FIELDS = {
    "Configuration",
    "CreatedAt",
    "UpdatedAt",
    "IsActive",
    "Description",
    "Managed",
    "BdaProjectArn",
    "BdaSyncStatus",
    "BdaLastSyncedAt",
}

# The version used when no IsActive row can be resolved. It always exists (the
# host seeds Config#default) but carries no feature hooks, so resolving to it
# unintentionally is the silent-no-hooks failure mode of issue #599.
_FALLBACK_VERSION = "default"


class _LazyClient:
    """A boto3 client or resource built on first use rather than at import.

    Building them at import is the right default for a Lambda handler — a warm
    invocation reuses the object, and the runtime always sets ``AWS_REGION``. It
    stops being harmless once something other than the runtime imports the
    module: a suite under ``lib/idp_common_pkg/tests`` puts this directory on
    ``sys.path`` and imports it, so a regional-only client was constructed at
    import and the only thing standing between that and a hard error with no
    region was an ``os.environ.setdefault("AWS_DEFAULT_REGION", ...)`` in a
    ``conftest.py`` several directories above the suite. Checked by
    ``patterns/unified/tests/test_handler_imports_are_region_free.py``.

    Deliberately a proxy rather than an accessor function: every call site stays
    as it was, and the module attribute stays a *patchable object*, which is how
    the existing suites drive this code — both
    ``patch.object(index, "<name>")``, which replaces the proxy, and
    ``monkeypatch.setattr(mod.<name>, "Table", ...)``, which sets an attribute on
    it. No ``__slots__``, for the second of those: the patch needs a ``__dict__``
    to put the attribute in, and an instance attribute shadows ``__getattr__`` so
    the patch takes effect.

    The lock costs nothing here (this dispatcher is single-threaded; one Lambda
    container serves one invocation at a time) and keeps this class identical to
    the copy in ``test_execution_aggregation_function``, where a
    ``ThreadPoolExecutor`` means first use really can be concurrent. Two identical
    copies rather than one shared helper because this function's
    ``requirements.txt`` is deliberately ``boto3`` only — it takes no dependency on
    ``idp_common``.

    ⚠️ Be precise about what the lock buys: it is **per instance**, so it
    guarantees no two threads build *this* proxy — not that no two threads build a
    boto3 client concurrently, which is the thing botocore's shared default session
    and loader cache actually need. In the aggregator that stronger property holds
    only because a ``dynamodb.Table(...)`` call on the **main thread** precedes the
    ``ThreadPoolExecutor``, so the session already exists by the time workers first
    touch ``s3_client``. Moving that call into a worker would silently lapse the
    protection, and no test would notice.
    """

    def __init__(self, build: Any) -> None:
        self._build = build
        self._lock = threading.Lock()
        self._obj: Any = None

    def __getattr__(self, name: str) -> Any:
        # Dunder lookups are refused WITHOUT building. Python probes these
        # implicitly — `copy.deepcopy(x)` asks for `__deepcopy__`, pickle asks for
        # `__reduce_ex__` — and a `__getattr__` that builds first turns a routine
        # probe into a client construction, so a deepcopy of this proxy would raise
        # NoRegionError from inside `copy`. Nothing here deep-copies one today; the
        # failure would be baffling if anything ever did.
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        # Everything below goes through __dict__ rather than attribute access. An
        # instance that skipped __init__ (object.__new__, or a copy/pickle
        # reconstruction) holds none of these, and `self._lock` would re-enter this
        # method and give RecursionError where AttributeError is the honest answer.
        state = self.__dict__
        if "_obj" not in state:
            raise AttributeError(name)
        obj = state["_obj"]
        if obj is None:
            with state["_lock"]:
                obj = state["_obj"]
                if obj is None:
                    obj = state["_obj"] = state["_build"]()
        return getattr(obj, name)


_dynamodb = _LazyClient(lambda: boto3.resource("dynamodb"))
# Hooks run synchronously through this client, so its read timeout must cover
# the longest hook (the PII preprocessing hook budgets 900s); botocore's
# default ~60s read timeout would sever the invoke mid-run. Retries are
# disabled: hooks are not guaranteed idempotent, and the state machine's own
# Retry handles the transient Lambda.* errors.
_lambda = _LazyClient(
    lambda: boto3.client(
        "lambda",
        config=boto3.session.Config(
            read_timeout=910, connect_timeout=10, retries={"max_attempts": 0}
        ),
    )
)
_s3 = _LazyClient(lambda: boto3.client("s3"))


def _decompress_item(item: Dict[str, Any], strict: bool = False) -> Dict[str, Any]:
    """Inline mirror of idp_common.config.configuration_manager._decompress_item.
    Returns the config payload as a plain dict, regardless of whether the
    DDB row was stored compressed (gzip+base64) or inline.

    ``strict`` raises :class:`HookConfigUnreadable` where the lenient form returns
    ``{}``: a row that exists but cannot be decoded is not a row with no hooks.
    """
    storage = item.get("_config_storage")
    compressed = item.get("_compressed_config")
    if storage == "compressed" and compressed is not None:
        try:
            raw = compressed.value if hasattr(compressed, "value") else compressed
            if isinstance(raw, str):
                raw = base64.b64decode(raw)
            text = gzip.decompress(raw).decode("utf-8")
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except Exception as exc:  # noqa: BLE001
            logger.warning("Config decompress failed: %s", exc)
            if strict:
                raise HookConfigUnreadable(f"Config decompress failed: {exc}") from exc
            return {}
        # Decoded, but not to an object.
        if strict:
            raise HookConfigUnreadable("Config decompress produced no object")
        return {}
    if storage == "compressed" and strict:
        # Marked compressed with no body: a half-written row, not one with no hooks.
        raise HookConfigUnreadable("Config row is marked compressed but has no body")
    return {
        k: v
        for k, v in item.items()
        if k not in _CONFIG_METADATA_FIELDS and not k.startswith("_")
    }


def _resolve_active_version(
    table: Any, pinned: Optional[str], strict: bool = False
) -> Optional[str]:
    """Determine which config version's hooks the dispatcher should read.

    Order: explicit pin from the document → IsActive=true row → default.
    Returns the version segment ("claims-pack-v0.1.0", "default", …) or
    None if the active row's key is malformed.

    The scan MUST paginate. DynamoDB applies both `Limit` and the implicit
    1MB page size to the items *examined*, not the items that pass
    `FilterExpression` — so a single scan call returns "no active version"
    whenever the active row happens to sort beyond the first page, which
    gets likelier with every config version an admin saves or feature
    installs. Falling back to `Config#default` then silently disables every
    registered hook while the workflow still succeeds: the exact
    growth-triggered failure in issue #599, observed live with the active row
    at scan position 33 of 35.

    ``strict`` raises :class:`HookConfigUnreadable` when the scan itself fails,
    instead of falling back to ``default``: a failed read says nothing about
    which version is active, and guessing ``default`` skips the hooks of every
    other version.
    """
    if pinned:
        return pinned
    # The active-profile pointer resolves this in one get_item; the scan below
    # stays as the fallback for a stack that has not activated a profile since
    # the pointer was introduced.
    try:
        pointer = table.get_item(
            Key={"Configuration": "Config#__active"},
            ProjectionExpression="ActiveVersion",
        ).get("Item")
        if pointer and pointer.get("ActiveVersion"):
            return str(pointer["ActiveVersion"])
    except Exception as exc:  # noqa: BLE001
        # Not raised even under `strict`: the pointer is a cache, and the scan
        # below reads the same answer from the profiles' IsActive flags, which
        # activation always sets first, and raises if it fails.
        logger.warning("Active-profile pointer read failed (%s); scanning instead", exc)
    scan_kwargs: Dict[str, Any] = {
        "FilterExpression": "begins_with(Configuration, :p) AND IsActive = :t",
        "ExpressionAttributeValues": {":p": "Config#", ":t": True},
        "ProjectionExpression": "Configuration",
    }
    try:
        while True:
            resp = table.scan(**scan_kwargs)
            for item in resp.get("Items") or []:
                key = item["Configuration"]
                return key.split("#", 1)[1] if "#" in key else None
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            scan_kwargs["ExclusiveStartKey"] = last_key
    except Exception as exc:  # noqa: BLE001
        logger.warning("Active-version scan failed: %s", exc)
        if strict:
            raise HookConfigUnreadable(f"Active-version scan failed: {exc}") from exc
        return _FALLBACK_VERSION
    # A full scan found no IsActive row. Distinct from the common no-op of
    # "the active version simply has no hooks for this point", so log it at
    # WARNING — this is the shape that hid #599 for over an hour.
    logger.warning(
        "No active Config# version found after a full scan of the "
        "ConfigurationTable; falling back to Config#default. Hooks registered "
        "in a feature's own config version will NOT run."
    )
    return _FALLBACK_VERSION


_VALID_ON_ERROR = ("continue", "skip-remaining", "fail")


def _normalize_on_error(raw: Any, feature_id: str) -> tuple[str, Optional[str]]:
    """Map a stored `onError` value to one this dispatcher acts on.

    Returns ``(policy, invalid_value_or_None)``. An unrecognised value degrades
    to ``continue`` — but LOUDLY, and the offending value is returned so the
    caller can surface it in the dispatcher's result and therefore in the Step
    Functions execution history. Silently degrading is precisely the shape of
    #919: the artifact says one thing, the decision point does another, and
    nothing records the disagreement.

    Why ``continue`` rather than the fail-closed ``fail``, which is normally the
    right default for a security gate:

    * An unrecognised value can only reach here from a record written BEFORE
      `IDPConfig.PipelineHook.onError` became a `Literal`, or by a writer that
      bypasses `IDPConfig`. In every such case the deployment is ALREADY running
      with that value interpreted as ``continue``, so nobody can be depending on
      ``fail`` semantics from it. Promoting it to ``fail`` on upgrade cannot
      rescue a gate that ever worked, but it WOULD start failing every document
      at that hook point — an availability regression the operator did not ask
      for and did not change anything to trigger.
    * It is also the forward-compatible reading. If a later release adds a policy
      name, an older dispatcher reading a newer config record degrades to
      "observe" rather than aborting every document.

    The security hole that argument leaves — an operator typo like ``"Fail"``
    meaning to gate, silently inert — is closed at the WRITE boundary instead
    (`Literal` in `idp_common.config.models`, `enum` in `template.yaml`,
    validation in `register_feature_hooks`) and made discoverable for
    already-stored records by the warning below. That is a better place for it:
    rejecting the typo when it is written tells the operator while they are
    looking, rather than at 3am on an unrelated document.
    """
    if raw is None or raw == "":
        return "continue", None
    if isinstance(raw, str) and raw in _VALID_ON_ERROR:
        return raw, None
    logger.warning(
        "Hook %s declares onError=%r, which is not one of %s — treating it as "
        "'continue' (the hook will NOT gate the pipeline). If this hook is meant "
        "to gate, fix the value to 'fail' in the configuration; a case or spelling "
        "variant is not recognised.",
        feature_id,
        raw,
        list(_VALID_ON_ERROR),
    )
    return "continue", str(raw)


def _normalize_hook(h: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Validate + normalize one hook entry. Returns None if disabled or arn-less.
    Generic `args` is an optional list of {key, value} string pairs the hook
    reads its own settings from (keeps the platform hook-agnostic)."""
    if not isinstance(h, dict) or h.get("enabled") is False:
        return None
    arn = h.get("arn")
    if not arn:
        return None
    raw_args = h.get("args")
    args = (
        [a for a in raw_args if isinstance(a, dict) and "key" in a]
        if isinstance(raw_args, list)
        else []
    )
    feature_id = h.get("featureId") or "unknown"
    on_error, on_error_invalid = _normalize_on_error(h.get("onError"), feature_id)
    return {
        "featureId": feature_id,
        "arn": arn,
        "order": int(h.get("order", 100)) if h.get("order") is not None else 100,
        "onError": on_error,
        # Non-None only when the stored value was unrecognised. Carried through so
        # the per-hook result records it and an operator reading the execution
        # history sees WHY a hook they expected to gate did not.
        "onErrorInvalid": on_error_invalid,
        "args": args,
        # Admin kill-switch for document mutation on a per-hook basis. Defaults
        # to True (a registered hook is already admin-approved and IAM-gated,
        # and can already rewrite the S3 objects the document points at), but an
        # admin can pin a specific hook to observe-only.
        "allowDocumentUpdate": h.get("allowDocumentUpdate") is not False,
    }


def _load_config_payload(
    table: Any, version: str, strict: bool = False
) -> Dict[str, Any]:
    """The whole Config#<version> payload as a plain dict ({} if unreadable,
    unless ``strict``).

    One GetItem. The `preprocessing` invocation makes two calls here — one for its
    own hooks via :func:`_read_hooks_from_config` and one for the unreachable-hook
    audit, which needs sections that read does not cover (see
    :func:`_unreachable_hook_report`). Every other hook point makes one.

    ``strict`` raises :class:`HookConfigUnreadable` on a failed read or an
    undecodable row. The dispatch path and the policy check read strictly, so an
    unreadable row cannot be mistaken for one with no hooks; the unreachable-hook
    audit reads leniently, because it reports and never gates.
    """
    item = _load_config_item(table, version, strict=strict)
    return _decompress_item(item, strict=strict) if item else {}


def _load_config_item(
    table: Any, version: str, strict: bool = False
) -> Dict[str, Any]:
    """The ``Config#<version>`` item as stored, with its metadata attributes
    (``PublishedRevision``), or ``{}``. :func:`_load_config_payload` says when it
    raises instead."""
    try:
        resp = table.get_item(Key={"Configuration": f"Config#{version}"})
    except Exception as exc:  # noqa: BLE001
        logger.warning("Config row read failed for version=%s: %s", version, exc)
        if strict:
            raise HookConfigUnreadable(
                f"Config row read failed for version={version}: {exc}"
            ) from exc
        return {}
    item = resp.get("Item") or {}
    if not item:
        # The fallback version when no profile is active: a row that does not exist
        # cannot carry a gating hook, so its absence is an answer ("no hooks"), and
        # a stack with no active profile and no default row keeps processing.
        if strict and version != _FALLBACK_VERSION:
            # A version that was named but has no row (deleted while a document
            # pinned to it was in flight, say) says nothing about its hooks; it is
            # not "no hooks registered".
            raise HookConfigUnreadable(f"Config row for version={version} is absent")
        return {}
    return item


def _whole_number(raw: Any) -> Optional[int]:
    """A stored revision number (a DynamoDB ``Decimal``, an int or text) as an
    int, else None."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        number = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return number if number >= 1 else None


def _revision_body(version: str, revision: int) -> Optional[Dict[str, Any]]:
    """The stored body of revision ``revision`` of ``version``, or None when it is
    not there (deleted, pruned or expired).

    The object ``idp_common.config.revisions.ConfigRevisionStore.get_body`` reads:
    gzip-compressed JSON under ``config_revisions/<profile>/<nnnnnn>.json.gz`` in
    the Configuration bucket. Any other failure raises
    :class:`HookConfigUnreadable`: a body that could not be read says nothing
    about the tables in it.
    """
    if not _CONFIG_BUCKET:
        raise HookConfigUnreadable(
            f"Revision r{revision} of '{version}' cannot be read: "
            "CONFIGURATION_BUCKET is not set"
        )
    if not _SAFE_PROFILE_RE.match(version):
        raise HookConfigUnreadable(
            f"Invalid configuration profile name: {version!r}"
        )
    key = f"{_REVISION_PREFIX}/{version}/{revision:06d}.json.gz"
    try:
        raw = _s3.get_object(Bucket=_CONFIG_BUCKET, Key=key)["Body"].read()
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code")
        if code in ("NoSuchKey", "404", "NotFound"):
            return None
        raise HookConfigUnreadable(
            f"Revision r{revision} of '{version}' could not be read: {exc}"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise HookConfigUnreadable(
            f"Revision r{revision} of '{version}' could not be read: {exc}"
        ) from exc
    try:
        try:
            text = gzip.decompress(raw).decode("utf-8")
        except OSError:
            # Tolerated, as the configuration manager tolerates it: every write
            # is gzipped.
            text = raw.decode("utf-8")
        body = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        raise HookConfigUnreadable(
            f"Revision r{revision} of '{version}' could not be decoded: {exc}"
        ) from exc
    if not isinstance(body, dict):
        raise HookConfigUnreadable(
            f"Revision r{revision} of '{version}' is not an object"
        )
    return body


def _routing_for_run(
    table: Any,
    version: str,
    head_item: Dict[str, Any],
    head_payload: Dict[str, Any],
    document: Any,
) -> Dict[str, Any]:
    """``{"routing": <section>}``: the routing section whose tables run at a hook
    point, the one the Review Routing function evaluates for this run.

    That function loads the configuration with ``get_config(version, revision)``,
    so this reads what that reads:

    - The revision the document is pinned to (``config_revision``). When it is
      the profile's published revision, or the document names none, that is the
      head: the configuration manager reads the head for an unpinned document,
      and the head holds the published revision's content. Any other revision is
      read from its stored body.
    - Resolved against ``default``, as ``_resolve_against_default`` merges: a
      ``routing`` section that holds ``tables`` keeps them, and one that does not
      (absent, or without the key) takes ``default``'s.

    A revision whose body is gone, and a read that fails, raise
    :class:`HookConfigUnreadable`: the Review Routing function cannot load that
    configuration either, so the document does not go on without its tables.
    """
    raw_revision = (
        document.get("config_revision") if isinstance(document, dict) else None
    )
    revision = _whole_number(raw_revision)
    if raw_revision not in (None, "") and revision is None:
        raise HookConfigUnreadable(
            f"The document's revision {raw_revision!r} is no number"
        )
    published = _whole_number((head_item or {}).get("PublishedRevision"))
    if revision is None or revision == published:
        source = head_payload
    else:
        body = _revision_body(version, revision)
        if body is None:
            raise HookConfigUnreadable(
                f"Revision r{revision} of '{version}' is not available"
            )
        source = body
    routing = source.get("routing")
    if isinstance(routing, dict) and "tables" in routing:
        return {"routing": routing}
    if routing is not None and not isinstance(routing, dict):
        # A section of the wrong shape, which the strict read refuses.
        return {"routing": routing}
    if version == _FALLBACK_VERSION:
        return {"routing": routing}
    default_routing = _load_config_payload(table, _FALLBACK_VERSION, strict=True).get(
        "routing"
    )
    if not isinstance(default_routing, dict):
        return {"routing": routing}
    return {"routing": {**default_routing, **(routing or {})}}


def _hooks_from_payload(
    payload: Dict[str, Any],
    point: str,
    strict: bool = False,
    routing: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """The enabled, normalized hooks registered at `point` in a config payload.

    Two shapes:
      - flat points (`preprocessing`, `postprocessing`): a SINGLE inline hook —
        arn/args/onError/enabled live directly on the section (not a list).
      - post-step points: a `<section>.postHook` LIST.

    The routing tables at the point's stage are entries of the list too, read
    from ``routing`` (``{"routing": <section>}``, see :func:`_routing_for_run`)
    when it is given, else from ``payload``.

    ``strict`` raises :class:`HookConfigUnreadable` for a section or hook list of
    the wrong shape, which the lenient form reads as "no hooks".
    """
    step = _HOOK_TO_STEP.get(point)
    if not step:
        logger.warning("Unknown hook point %s", point)
        return []
    # Absent means no hooks; any other non-object (``[]``, ``""``) is a wrong shape.
    step_block = payload.get(step)
    if step_block is None:
        step_block = {}
    if not isinstance(step_block, dict):
        if strict:
            raise HookConfigUnreadable(f"Config section {step!r} is not an object")
        return []

    # Flat points: the section IS the single hook (flattened arn/args/...).
    if _is_flat_hook_point(point):
        h = _normalize_hook(step_block)
        return [h] if h else []

    # Post-step points: a list under <section>.postHook.
    raw = step_block.get("postHook")
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        if strict:
            raise HookConfigUnreadable(f"Config {step}.postHook is not a list")
        return []
    valid = [n for n in (_normalize_hook(h) for h in raw) if n]
    tables = _tables_from_payload(
        payload if routing is None else routing, point, strict=strict
    )
    # Lower order first; on a tie the Lambda hooks run before a table, the hooks
    # by featureId and the tables in the order the section lists them.
    valid.sort(key=lambda h: (h["order"], h["featureId"]))
    entries = [(h["order"], 0, h["featureId"], 0, h) for h in valid]
    entries += [(t["order"], 1, "", t["position"], t) for t in tables]
    entries.sort(key=lambda entry: entry[:4])
    return [entry[4] for entry in entries]


def _table_order(raw: Any) -> Optional[int]:
    """A stored `order` as an int (rows store numbers as text), else None."""
    if raw is None or raw == "":
        return _DEFAULT_ORDER
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _tables_from_payload(
    payload: Dict[str, Any], point: str, strict: bool = False
) -> List[Dict[str, Any]]:
    """The enabled routing tables at `point`'s stage, as entries of its list.

    Each is `{kind, featureId, tableId, order, position, onError}`. `onError` is
    always `fail`: a table entry fails closed, and a policy check counts it as a
    gate. `strict` raises :class:`HookConfigUnreadable` for a routing section or a
    table at this stage of the wrong shape; a table there that cannot be read is
    not a table that is not there.
    """
    stage = _HOOK_TO_STAGE.get(point)
    if stage is None:
        return []
    routing = payload.get("routing")
    if routing is None:
        return []
    tables = routing.get("tables") if isinstance(routing, dict) else None
    if not isinstance(tables, list):
        if strict:
            raise HookConfigUnreadable("Config routing.tables is not a list")
        return []
    found: List[Dict[str, Any]] = []
    for position, table in enumerate(tables):
        if not isinstance(table, dict) or table.get("stage") != stage:
            continue
        if table.get("enabled") is False:
            continue
        table_id = table.get("id")
        order = _table_order(table.get("order"))
        if not isinstance(table_id, str) or not table_id or order is None:
            if strict:
                raise HookConfigUnreadable(
                    f"Config routing table #{position + 1} at {stage} has no id or "
                    f"no whole-number order"
                )
            continue
        found.append(
            {
                "kind": _TABLE_ENTRY,
                "featureId": f"routing-table:{table_id}",
                "tableId": table_id,
                "stage": stage,
                "order": order,
                "position": position,
                "onError": "fail",
                "onErrorInvalid": None,
                "arn": "",
                "args": [],
            }
        )
    return found


def _read_hooks_from_config(
    table: Any,
    version: str,
    point: str,
    strict: bool = False,
    document: Any = None,
) -> List[Dict[str, Any]]:
    """Read the enabled, normalized hooks for `point` from Config#<version>, and
    the routing tables at its stage from the configuration ``document`` is
    processed with (:func:`_routing_for_run`)."""
    item = _load_config_item(table, version, strict=strict)
    payload = _decompress_item(item, strict=strict) if item else {}
    routing = None
    if point in _HOOK_TO_STAGE:
        try:
            routing = _routing_for_run(table, version, item, payload, document)
        except HookConfigUnreadable:
            if strict:
                raise
            routing = {"routing": None}
    return _hooks_from_payload(payload, point, strict=strict, routing=routing)


def _coerce_bool(raw: Any) -> Optional[bool]:
    """A stored config flag as a bool, or None when it is not a boolean at all.

    Config rows are written with their values STRINGIFIED (see
    ConfigurationRecord.to_dynamodb_item), so `use_aws_blueprints` arrives as `"true"` or
    `"false"` as often as a real bool. Returning None for anything else keeps the
    audit below silent rather than guessing a processing mode from a value it does
    not understand — a wrong guess would name the wrong set of hooks as inert.
    """
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        lowered = raw.strip().lower()
        if lowered in ("true", "1", "yes"):
            return True
        if lowered in ("false", "0", "no", ""):
            return False
    return None


def _resolve_use_bda(document: Any) -> Optional[bool]:
    """Which branch CheckProcessingMode will take, or None if undeterminable.

    Read from the DOCUMENT and nowhere else, because `$.document.use_bda` is the
    path the Choice itself switches on (the queue processor injects it from the
    resolved config), so it is the branch this execution will take even if the
    config row has changed since.

    The configuration is deliberately NOT a fallback. With the key absent from the
    document the Choice cannot select the BDA branch — it takes `Default`, and if
    the unresolvable path fails the execution outright then no branch runs at all —
    so a config row saying `use_aws_blueprints: true` would name hooks as unreachable that are
    in fact about to run. That is the wrong answer in the only situation the
    fallback could apply to (a hand-started execution or a redrive), so `None` and
    silence is the honest result.
    """
    if isinstance(document, dict):
        # `use_bda` first: it is the field CheckProcessingMode reads in this
        # release (see the queue processor), so it is the branch taken.
        return _coerce_bool(
            document.get("use_bda", document.get("use_aws_blueprints"))
        )
    return None


def _unreachable_hook_report(
    config_payload: Dict[str, Any], document: Any
) -> List[Dict[str, Any]]:
    """Registered hooks at points THIS execution's branch will never invoke.

    `postOcr`, `postClassification` and `postExtraction` exist only on the
    Pipeline branch of the state machine: BDA performs OCR, classification and
    extraction inside one Bedrock Data Automation invocation, so there is no
    separate state to hook after. A hook registered at one of them under
    `use_aws_blueprints: true` is never invoked — and neither is its `onError: fail` gate,
    which is the fail-open in #982. Nothing else can report it: the dispatcher is
    the only component that runs, and at those points it does not.

    So `preprocessing` — the one point ahead of the routing Choice, reached in
    both modes — audits the whole hook set once and returns what it finds. The
    caller logs it AND puts it in the dispatcher's result, which the state machine
    stores at `$.HookResults.preprocessing`, so it lands in the execution history
    where an operator looking at a completed document can actually find it.

    Returns one entry per (point, hook), ordered by point then registration order.
    Empty when the branch reaches every point, when no hooks are registered at an
    unreachable one, or when the processing mode could not be determined.
    """
    use_bda = _resolve_use_bda(document)
    if use_bda is None:
        logger.info(
            "The document carries no use_bda, so the branch this execution will "
            "take is not knowable here; skipping the unreachable-hook audit"
        )
        return []
    mode = "bda" if use_bda else "pipeline"
    report: List[Dict[str, Any]] = []
    for point in sorted(unreachable_hook_points(use_bda)):
        for hook in _hooks_from_payload(config_payload, point):
            if hook.get("kind") == _TABLE_ENTRY:
                # A save refuses a table at a stage the mode does not reach.
                continue
            report.append(
                {
                    "hookPoint": point,
                    "featureId": hook["featureId"],
                    "arn": hook["arn"],
                    "onError": hook["onError"],
                    "processingMode": mode,
                    "message": (
                        f"Hook {hook['featureId']} is registered at {point} with "
                        f"onError={hook['onError']}, but the {mode} processing mode "
                        f"has no {point} state, so this hook is NOT invoked for this "
                        f"document and its onError policy cannot gate it. Register "
                        f"it at `preprocessing` (which runs in both modes) or run "
                        f"the pipeline mode."
                    ),
                }
            )
    return report


def _set_preprocessing_status(document: Any) -> None:
    """Best-effort: flip the doc row's ObjectStatus to PREPROCESSING while a
    preprocessing hook runs, so the UI shows a real step name instead of the
    generic RUNNING (mirrors how OCR/CLASSIFYING/... set per-step statuses).

    Minimal, idp_common-free write (this function deliberately has no layer
    deps). Never fatal — a preprocessing hook must not fail because a status
    cosmetic couldn't be written. The next step (OCR etc.) or the workflow
    tracker overwrites the status, so no reset is needed here."""
    if not _TRACKING_TABLE or not isinstance(document, dict):
        return
    doc_id = document.get("document_id") or document.get("input_key")
    if not doc_id:
        return
    try:
        _dynamodb.Table(_TRACKING_TABLE).update_item(
            Key={"PK": f"doc#{doc_id}", "SK": "none"},
            UpdateExpression="SET #s = :s",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#s": "ObjectStatus"},
            ExpressionAttributeValues={":s": "PREPROCESSING"},
        )
    except Exception as exc:  # noqa: BLE001
        logger.info("Could not set PREPROCESSING status for %s: %s", doc_id, exc)


def _doc_identity(doc: Any) -> Dict[str, Any]:
    """The immutable identity fields present on a document payload.

    Works on both shapes the workflow passes around: a full document dict
    (`id`/`input_key`/…) and a compressed wrapper (`document_id`/`s3_uri`/…).
    Only fields actually present are returned, so a compressed wrapper (which
    carries `document_id` but not `input_key`) is compared on what it has.
    """
    if not isinstance(doc, dict):
        return {}
    return {f: doc[f] for f in _IMMUTABLE_DOC_FIELDS if f in doc}


def _identity_matches(previous: Any, candidate: Any) -> Optional[str]:
    """None if `candidate` keeps `previous`'s identity, else a reason string.

    A compressed wrapper's `document_id` and a full dict's `id` are the same
    logical value, so they are compared against each other as well — this
    catches a hook that decompresses, changes `id`, and returns an inline dict.
    """
    prev_id = _doc_identity(previous)
    cand_id = _doc_identity(candidate)
    prev_logical = prev_id.get("id") or prev_id.get("document_id")
    cand_logical = cand_id.get("id") or cand_id.get("document_id")
    if prev_logical is not None and cand_logical is not None:
        if str(prev_logical) != str(cand_logical):
            return (
                f"document identity changed: {prev_logical!r} -> {cand_logical!r}"
            )
    for f in _IMMUTABLE_DOC_FIELDS:
        if f in prev_id and f in cand_id and prev_id[f] != cand_id[f]:
            return f"immutable field {f!r} changed: {prev_id[f]!r} -> {cand_id[f]!r}"
    return None


def _identity_value(value: Any) -> Optional[str]:
    """An identity value for comparison: unset (None or empty) is one value.

    The normalisation Document.decompress() applies, so the dispatcher and every
    later step agree on what "the same identity" means."""
    if value is None or value == "":
        return None
    return str(value)


def _body_identity(doc: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The identity a later step will see in a full document dict.

    Read the way Document.from_dict reads it: `id` falls back to `input_key` only
    when the key is absent, and an absent field is unset."""
    identity = {"id": _identity_value(doc.get("id", doc.get("input_key")))}
    identity.update(
        {f: _identity_value(doc.get(f)) for f in _DOCUMENT_IDENTITY_FIELDS}
    )
    return identity


def _read_document_body(
    s3_uri: Any,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Read the stored body a compressed reference points at.

    Document.decompress() reads the KEY against the consumer's working bucket.
    A returned reference has already been held to that bucket by
    _validate_compressed_ref, and an inbound one names it, so reading the URI's
    own bucket reads the body a later step will load."""
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        return None, f"compressed document reference has invalid s3_uri: {s3_uri!r}"
    bucket, _, key = s3_uri[len("s3://") :].partition("/")
    try:
        response = _s3.get_object(Bucket=bucket, Key=key)
        body = json.loads(response["Body"].read())
    except Exception as exc:  # noqa: BLE001
        return None, f"could not read the document stored at {s3_uri}: {exc}"
    if not isinstance(body, dict):
        return None, f"the document stored at {s3_uri} is not an object"
    return body, None


def _run_identity(
    previous: Any,
) -> Tuple[Optional[Dict[str, Optional[str]]], Optional[str]]:
    """The identity of the document the run is processing, from the inbound one.

    An inline inbound document carries it. A compressed wrapper from
    Document.compress() (or from this dispatcher) carries it too; one written by
    an older release carries only `document_id`, and then its stored body is
    read. Returns (identity, None), or (None, reason) when it cannot be known, in
    which case no update can be checked and so none is taken."""
    if not isinstance(previous, dict):
        return None, "the inbound document is not an object"
    if previous.get("compressed") is not True:
        return _body_identity(previous), None
    if all(f in previous for f in _DOCUMENT_IDENTITY_FIELDS):
        identity = {"id": _identity_value(previous.get("document_id"))}
        identity.update(
            {f: _identity_value(previous[f]) for f in _DOCUMENT_IDENTITY_FIELDS}
        )
        return identity, None
    body, reason = _read_document_body(previous.get("s3_uri"))
    if reason or body is None:
        return None, reason or "could not read the inbound document"
    return _body_identity(body), None


def _identity_differs(
    run: Dict[str, Optional[str]], seen: Dict[str, Optional[str]], where: str
) -> Optional[str]:
    """None if every field in `seen` equals the run's, else a reason string."""
    for f, value in seen.items():
        if value != run.get(f):
            if f == "id":
                return (
                    f"document identity changed in the {where}: "
                    f"{run.get(f)!r} -> {value!r}"
                )
            return (
                f"immutable field {f!r} changed in the {where}: "
                f"{run.get(f)!r} -> {value!r}"
            )
    return None


def _check_update_identity(
    previous: Any, candidate: Dict[str, Any]
) -> Tuple[Optional[Dict[str, Optional[str]]], Optional[str]]:
    """Hold a hook's returned document to the run's identity.

    Returns (run_identity, None) when the update keeps it, else (None, reason).
    The identity is checked on what a later step will LOAD: the document itself
    when it is inline, and the body at its URI when it is a compressed
    reference, because that body is the hook's and the wrapper only describes
    it. The body is read only after _validate_compressed_ref has bounded which
    objects may be read. The wrapper the dispatcher returns then carries the
    run's identity, which Document.decompress() checks the body against at
    every later step (see _stamp_identity).
    """
    reason = _identity_matches(previous, candidate)
    if reason:
        return None, reason
    compressed = candidate.get("compressed") is True
    if compressed:
        # First, so a reference that may not be read is refused unread.
        reason = _validate_compressed_ref(candidate)
        if reason:
            return None, reason
    run, reason = _run_identity(previous)
    if reason or run is None:
        return None, reason or "the run's document identity is unknown"
    if not compressed:
        # An inline document that omits a field keeps the run's value: the
        # dispatcher writes this body, and _fill_inline_identity puts it there.
        # A field it SETS, empty included, must be the run's.
        present = {
            f: v for f, v in _body_identity(candidate).items() if f in candidate
        }
        reason = _identity_differs(run, present, "document")
        return (None, reason) if reason else (run, None)
    # The reference's own fields, where it carries them; the body decides the
    # rest, and the wrapper returned carries the run's identity either way.
    on_wrapper = (
        {"id": _identity_value(candidate["document_id"])}
        if "document_id" in candidate
        else {}
    )
    on_wrapper.update(
        {
            f: _identity_value(candidate[f])
            for f in _DOCUMENT_IDENTITY_FIELDS
            if f in candidate
        }
    )
    reason = _identity_differs(run, on_wrapper, "reference")
    if reason:
        return None, reason
    body, reason = _read_document_body(candidate.get("s3_uri"))
    if reason or body is None:
        return None, reason or "could not read the referenced document"
    reason = _identity_differs(run, _body_identity(body), "stored document")
    return (None, reason) if reason else (run, None)


def _fill_inline_identity(
    doc: Dict[str, Any], run: Dict[str, Optional[str]]
) -> Dict[str, Any]:
    """A copy of an inline document with every identity field it omits set to
    the run's, so the body the dispatcher stores is the run's document."""
    filled = dict(doc)
    for field in ("id",) + _DOCUMENT_IDENTITY_FIELDS:
        if field not in filled:
            filled[field] = run[field]
    return filled


def _stamp_identity(resolved: Dict[str, Any], run: Dict[str, Optional[str]]) -> None:
    """Put the run's identity on the wrapper the dispatcher returns, in place.

    The update was already proven to carry it; on the wrapper it is what
    Document.decompress() holds the stored body to at every later step."""
    resolved["document_id"] = run["id"]
    for field in _DOCUMENT_IDENTITY_FIELDS:
        resolved[field] = run[field]


def _validate_compressed_ref(ref: Dict[str, Any]) -> Optional[str]:
    """None if `ref` is a usable compressed-document wrapper, else a reason.

    Two constraints, both load-bearing:

    1. `s3_uri` must name an object under `compressed_documents/` in THIS
       stack's working bucket. Downstream, Document.decompress() parses the URI
       but *discards its bucket*, reading the KEY against the consumer's own
       working bucket — so an unconstrained URI is a key-injection vector: a
       hook could point at any object in the working bucket (e.g. another
       document's `sections/N/result.json`) and have the next step deserialize
       it as this document. The identity check reads the body at the URI, and
       relies on this constraint to bound which objects it may read.

    2. `sections` must be a list of STRING section ids: the workflow's
       ProcessSections Map iterates that list directly (ItemsPath
       $.ClassificationResult.document.sections), so a malformed value would
       fail the whole execution rather than just the hook.
    """
    s3_uri = ref.get("s3_uri")
    if not isinstance(s3_uri, str) or not s3_uri.startswith("s3://"):
        return f"compressed document reference has invalid s3_uri: {s3_uri!r}"
    bucket, _, key = s3_uri[len("s3://") :].partition("/")
    if not key:
        return f"compressed document reference s3_uri has no key: {s3_uri!r}"
    # Only enforceable when the dispatcher knows its own working bucket. It
    # always does in a deployed stack (the template sets WORKING_BUCKET); the
    # guard keeps the check from rejecting everything if it is ever unset.
    if _WORKING_BUCKET and bucket != _WORKING_BUCKET:
        return (
            f"compressed document reference points at bucket {bucket!r}, not "
            f"the working bucket {_WORKING_BUCKET!r}"
        )
    if not key.startswith(_COMPRESSED_DOC_PREFIX):
        return (
            f"compressed document reference key {key!r} is outside the "
            f"{_COMPRESSED_DOC_PREFIX!r} prefix"
        )
    sections = ref.get("sections")
    if sections is not None:
        if not isinstance(sections, list) or not all(
            isinstance(s, str) for s in sections
        ):
            return (
                "compressed document reference `sections` must be a list of "
                f"section-id strings, got {type(sections).__name__}"
            )
    return None


def _compress_inline_document(
    doc: Dict[str, Any], point: str, feature_id: str
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Spill a hook-returned INLINE document dict to the working bucket.

    Returns (compressed_wrapper, None) on success or (None, reason) on failure.
    Mirrors idp_common.models.Document.compress() so the wrapper is
    indistinguishable from one a step Lambda produced — the dispatcher stays
    deliberately free of the idp_common layer (see module docstring), so the
    ~15 lines are inlined rather than imported.
    """
    if not _WORKING_BUCKET:
        return None, "WORKING_BUCKET is not configured; cannot store inline document"
    doc_id = doc.get("id") or doc.get("input_key")
    if not doc_id:
        return None, "inline document has no id/input_key"
    try:
        body = json.dumps(doc, default=str).encode("utf-8")
    except Exception as exc:  # noqa: BLE001
        return None, f"inline document is not JSON-serializable: {exc}"
    if len(body) > _MAX_INLINE_DOC_BYTES:
        return None, (
            f"inline document is {len(body)} bytes, over the "
            f"{_MAX_INLINE_DOC_BYTES}-byte limit; return a compressed reference "
            "instead"
        )

    timestamp = str(int(time.time() * 1000))
    key = (
        f"{_COMPRESSED_DOC_PREFIX}{doc_id}/{timestamp}_hook_{point}_"
        f"{feature_id}_state.json"
    )
    try:
        _s3.put_object(
            Bucket=_WORKING_BUCKET,
            Key=key,
            Body=body,
            ContentType="application/json",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to store hook document for %s", doc_id)
        return None, f"could not store inline document in working bucket: {exc}"

    # Section ids only — the Map state iterates this list.
    sections = [
        s.get("section_id")
        for s in (doc.get("sections") or [])
        if isinstance(s, dict) and s.get("section_id") is not None
    ]
    status = doc.get("status")
    return {
        "document_id": doc_id,
        # The identity Document.compress() puts on its wrapper too, which
        # Document.decompress() checks the stored body against.
        **{f: doc.get(f) for f in _DOCUMENT_IDENTITY_FIELDS},
        "s3_uri": f"s3://{_WORKING_BUCKET}/{key}",
        "timestamp": timestamp,
        "status": status if isinstance(status, str) else str(status or ""),
        "num_pages": doc.get("num_pages", 0),
        "sections": [str(s) for s in sections],
        "config_version": doc.get("config_version"),
        "config_revision": doc.get("config_revision"),
        # As Document.compress writes it: present when the document carries them.
        **(
            {_RUN_OVERRIDES_FIELD: doc[_RUN_OVERRIDES_FIELD]}
            if isinstance(doc.get(_RUN_OVERRIDES_FIELD), dict)
            else {}
        ),
        "compressed": True,
    }, None


def _hold_config_pin(doc: Dict[str, Any], previous: Any, feature_id: str) -> None:
    """Set ``doc``'s profile and revision back to ``previous``'s, in place.

    The two decide the configuration later steps load, and
    ``config_version`` also resolves this dispatcher's hooks at later points. A
    field ``previous`` does not carry is left as the hook wrote it.
    """
    if not isinstance(previous, dict):
        return
    for field in _CONFIG_PIN_FIELDS:
        if field in previous and doc.get(field) != previous[field]:
            logger.warning(
                "Hook %s changed %s (%r -> %r); restoring the inbound value",
                feature_id,
                field,
                previous[field],
                doc.get(field),
            )
            doc[field] = previous[field]


def _hold_run_overrides(
    doc: Dict[str, Any], previous: Any, hook: Dict[str, Any], *, wrapper: bool
) -> None:
    """Set ``doc``'s run overrides back to ``previous``'s, in place.

    A run's overrides are ``previous``'s ``config_overrides``; absent means the
    run has none. An inline body gets them back, or loses any the hook added. A
    compressed reference points at a body the hook wrote, so its wrapper is given
    them, ``{}`` for none, and decompress takes them from it rather than the
    body. Logged by key, never by value. An entry whose kind may change them
    (``_OVERRIDES_EXEMPT_KINDS``) is left as it is.
    """
    if not isinstance(previous, dict) or hook.get("kind") in _OVERRIDES_EXEMPT_KINDS:
        return
    inbound = previous.get(_RUN_OVERRIDES_FIELD)
    held: Optional[Dict[str, Any]] = (
        dict(inbound) if isinstance(inbound, dict) else None
    )
    if wrapper and held is None:
        held = {}
    returned = doc.get(_RUN_OVERRIDES_FIELD)
    if (returned or None) != (held or None):
        logger.warning(
            "Hook %s changed %s (keys %s -> %s); restoring the inbound value",
            hook["featureId"],
            _RUN_OVERRIDES_FIELD,
            sorted(held or {}),
            sorted(returned) if isinstance(returned, dict) else returned,
        )
    if held is None:
        doc.pop(_RUN_OVERRIDES_FIELD, None)
    else:
        doc[_RUN_OVERRIDES_FIELD] = held


def _resolve_updated_document(
    result: Dict[str, Any],
    previous: Any,
    hook: Dict[str, Any],
    point: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Extract + validate a hook's `updatedDocument`, if it returned one.

    Returns (document_to_use, None) when the hook handed back a valid document,
    (None, None) when it returned no document at all (the read-only contract —
    by far the common case), or (None, reason) when it returned one the
    dispatcher refuses. On refusal the CALLER keeps the previous document, so a
    malformed hook response degrades to the historical passive behavior instead
    of corrupting the pipeline.
    """
    payload = result.get("result")
    if not isinstance(payload, dict) or _UPDATED_DOC_KEY not in payload:
        return None, None
    if not hook.get("allowDocumentUpdate", True):
        return None, (
            "hook returned updatedDocument but allowDocumentUpdate=false for "
            f"{hook['featureId']}"
        )

    candidate = payload.get(_UPDATED_DOC_KEY)
    if not isinstance(candidate, dict) or not candidate:
        return None, (
            f"updatedDocument must be a non-empty object, got "
            f"{type(candidate).__name__}"
        )

    run_identity, reason = _check_update_identity(previous, candidate)
    if reason or run_identity is None:
        return None, reason or "the run's document identity is unknown"
    if candidate.get("compressed") is not True:
        candidate = _fill_inline_identity(candidate, run_identity)

    if candidate.get("compressed") is True:
        reason = _validate_compressed_ref(candidate)
        if reason:
            return None, reason
        resolved = copy.deepcopy(candidate)
    else:
        # The body a later step decompresses carries the run's references, profile
        # and revision too, not the hook's: the same rules as the wrapper below.
        candidate = copy.deepcopy(candidate)
        inbound_refs = previous.get("review_results") if isinstance(previous, dict) else None
        if inbound_refs:
            candidate["review_results"] = inbound_refs
        else:
            candidate.pop("review_results", None)
        _hold_config_pin(candidate, previous, hook["featureId"])
        _hold_run_overrides(candidate, previous, hook, wrapper=False)
        resolved, reason = _compress_inline_document(
            candidate, point, hook["featureId"]
        )
        if reason or resolved is None:
            return None, reason or "could not process inline document"

    _carry_run_fields(resolved, previous, hook)
    _stamp_identity(resolved, run_identity)
    return resolved, None


def _carry_run_fields(
    resolved: Dict[str, Any], previous: Any, hook: Dict[str, Any]
) -> None:
    """Hold the run's own fields on a document a hook or a table handed back.

    In place: the profile and revision, the run's overrides (which a routing
    table's answer may change: ``_OVERRIDES_EXEMPT_KINDS``), the review result
    references, the state machine's control fields and the wrapper fields it
    reads. ``hook`` is the entry that returned the document.
    """
    feature_id = hook["featureId"]
    # The profile and revision decide the configuration for the REST of the run,
    # so a hook must not drop or repoint either. Restore the inbound values rather
    # than rejecting the whole update, since the hook's real intent is the
    # document content. A compressed reference points at a body the hook wrote,
    # so Document.decompress takes both from this wrapper. The run's overrides
    # decide it too, and are held the same way.
    _hold_config_pin(resolved, previous, feature_id)
    _hold_run_overrides(resolved, previous, hook, wrapper=True)

    # Carry forward the state machine's routing control fields, which are not
    # Document model fields and so are dropped by any hook that round-trips the
    # document through idp_common. Without this, losing `use_aws_blueprints` fails the
    # execution at CheckProcessingMode.
    #
    # Same treatment for the wrapper fields the state machine reads via JSONPath
    # (num_pages / status / sections): the dispatcher's inline path and
    # Document.compress() both emit them, but a hand-rolled compressed reference
    # need not, and an absent one fails the execution with States.Runtime rather
    # than degrading. Back-fill from the inbound document instead of rejecting —
    # the hook's intent is the content change, not the wrapper metadata.
    # The review result references are the run's, not the hook's: a hook cannot
    # add, drop or reorder them, exactly as it cannot change config_version
    # above. Held to the inbound document's value (absent stays absent).
    if isinstance(previous, dict):
        refs = previous.get("review_results")
        if resolved.get("review_results") != refs:
            if refs:
                resolved["review_results"] = refs
            else:
                resolved.pop("review_results", None)
    if isinstance(previous, dict):
        for field in _CONTROL_FIELDS + _REQUIRED_WRAPPER_FIELDS:
            if field in previous and field not in resolved:
                logger.info(
                    "Back-filling %r on the document returned by hook %s",
                    field,
                    feature_id,
                )
                resolved[field] = previous[field]


def _invoke_hook(hook: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        resp = _lambda.invoke(
            FunctionName=hook["arn"],
            InvocationType="RequestResponse",
            Payload=json.dumps(payload, default=str).encode("utf-8"),
        )
        body = resp.get("Payload")
        parsed: Any = None
        if body is not None:
            try:
                parsed = json.loads(body.read().decode("utf-8"))
            except Exception:  # noqa: BLE001
                parsed = None
        if resp.get("FunctionError"):
            return {
                "featureId": hook["featureId"],
                "arn": hook["arn"],
                "ok": False,
                "error": parsed or "Unknown FunctionError",
            }
        return {
            "featureId": hook["featureId"],
            "arn": hook["arn"],
            "ok": True,
            "result": parsed,
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("Hook invocation failed: %s", hook["arn"])
        return {
            "featureId": hook["featureId"],
            "arn": hook["arn"],
            "ok": False,
            "error": str(exc),
        }


def _prior_hook_results(
    state: Any, point: str, results: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """What the hooks before a table returned, in run order.

    The earlier points' results from the state machine's `$.HookResults` (the
    `hookResults` of the event), then this point's so far. Only what reading a
    `hook_result` needs: the point, the featureId, whether it succeeded and its
    result. Tables' own entries are left out.
    """
    prior: List[Dict[str, Any]] = []
    earlier = _RESULT_POINTS[: _RESULT_POINTS.index(point)] if point in _RESULT_POINTS else ()
    for earlier_point in earlier:
        block = state.get(earlier_point) if isinstance(state, dict) else None
        payload = block.get("Payload") if isinstance(block, dict) else None
        listed = payload.get("results") if isinstance(payload, dict) else None
        for entry in listed if isinstance(listed, list) else []:
            prior.extend(_result_view(earlier_point, entry))
    for entry in results:
        prior.extend(_result_view(point, entry))
    return prior


def _result_view(point: str, entry: Any) -> List[Dict[str, Any]]:
    if not isinstance(entry, dict) or entry.get("routingTable"):
        return []
    return [
        {
            "hookPoint": point,
            "featureId": entry.get("featureId"),
            "ok": entry.get("ok") is True,
            "result": entry.get("result"),
        }
    ]


def _table_failure(
    table: Dict[str, Any],
    point: str,
    why: str,
    refused: bool = False,
    recorded: bool = False,
) -> HookFatalError:
    """The error that stops the document. ``refused``: the table was evaluated,
    and the document cannot follow its outcome. ``recorded``: the Review Routing
    function already put the reason on the document's row."""
    what = (
        "answered with an outcome the document cannot follow"
        if refused
        else "could not be evaluated"
    )
    failure = HookFatalError(
        f"Routing table {table['tableId']} at {point} {what}, and a routing table "
        f"fails closed: {why}"
    )
    failure.recorded = recorded  # type: ignore[attr-defined]
    return failure


def _record_table_failure(
    document: Any, table: Dict[str, Any], failure: HookFatalError
) -> None:
    """Put why a table stopped the document on its tracking row, as the Review
    Routing function does for a failure it finds (``record_table_failure``).

    A document-level processing issue of the same shape
    (``idp_common.models.serialize_issue_list``), appended with one targeted
    write, so the status and the web UI name the reason rather than only the
    execution. Best effort: the document stops either way.
    """
    if getattr(failure, "recorded", False) or not _TRACKING_TABLE:
        return
    doc_id = (
        (document.get("document_id") or document.get("input_key") or document.get("id"))
        if isinstance(document, dict)
        else None
    )
    if not doc_id:
        return
    issue = {
        "stage": "routing",
        "severity": "error",
        "code": _TABLE_FAILED_ISSUE,
        "message": str(failure),
        "details": json.dumps({"stage": table["stage"], "table_id": table["tableId"]}),
    }
    try:
        _dynamodb.Table(_TRACKING_TABLE).update_item(
            Key={"PK": f"doc#{doc_id}", "SK": "none"},
            UpdateExpression=(
                "SET #i = list_append(if_not_exists(#i, :none), :issue), "
                "#c = if_not_exists(#c, :zero) + :one, #h = :yes"
            ),
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={
                "#i": "ProcessingIssues",
                "#c": "ProcessingIssueCount",
                "#h": "HasProcessingIssues",
            },
            ExpressionAttributeValues={
                ":none": [],
                ":issue": [issue],
                ":zero": 0,
                ":one": 1,
                ":yes": "true",
            },
        )
    except Exception:  # noqa: BLE001 — the document stops either way
        logger.warning(
            "Could not record the failure of routing table %s on %s",
            table["tableId"],
            doc_id,
            exc_info=True,
        )


def _table_wait(attempt: int) -> float:
    """The wait after the ``attempt``-th failed attempt, on the state's schedule."""
    return _TABLE_RETRY_SECONDS * _TABLE_RETRY_BACKOFF ** (attempt - 1)


def _invoke_can_pass(exc: Exception) -> bool:
    """Whether an invoke that did not complete can succeed on another try.

    Anything but a refusal can: a dropped connection, a throttle, a service fault.
    A refusal (a missing permission, a KMS key Lambda cannot use, a request that is
    invalid or too large) fails the same way every time.
    """
    response = getattr(exc, "response", None)
    error = response.get("Error") if isinstance(response, dict) else None
    code = (error or {}).get("Code")
    return not str(code or "").startswith(_REFUSED_INVOKE_CODES)


def _seconds_left(context: Any) -> Optional[float]:
    """The invocation's time left, or None when there is no Lambda context."""
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    if not callable(remaining):
        return None
    try:
        return float(remaining()) / 1000.0
    except Exception:  # noqa: BLE001
        return None


def _invoke_table(
    table: Dict[str, Any],
    event: Dict[str, Any],
    point: str,
    document: Any,
    prior: List[Dict[str, Any]],
    context: Any = None,
) -> Dict[str, Any]:
    """Have the Review Routing function evaluate one table; its answer.

    A transient failure is tried again on the post_extraction state's schedule
    (`_TABLE_RETRIES` times, waits from `_table_wait`), while the invocation has
    time for the wait and `_TABLE_RETRY_RESERVE_SECONDS` more. Any other failure,
    and a transient one that outlasts the attempts, raises
    :class:`HookFatalError`. The error is named by its type and message only:
    the function's message names no value the table read, and its stack trace
    is not copied into the execution history.
    """
    if not _ROUTING_FUNCTION_ARN:
        raise _table_failure(table, point, "ROUTING_FUNCTION_ARN is not set")
    payload = {
        "hook_stage": table["stage"],
        "table_id": table["tableId"],
        "execution_arn": event.get("executionArn"),
        "execution_input": event.get("executionInput"),
        "document": document,
        "hook_results": prior,
    }
    body = json.dumps(payload, default=str).encode("utf-8")
    why, refused, recorded = "", False, False
    for attempt in range(1, _TABLE_ATTEMPTS + 1):
        try:
            resp = _lambda.invoke(
                FunctionName=_ROUTING_FUNCTION_ARN,
                InvocationType="RequestResponse",
                Payload=body,
            )
        except Exception as exc:  # noqa: BLE001 — the invoke did not complete
            why, transient = f"{type(exc).__name__}: {exc}", _invoke_can_pass(exc)
        else:
            raw = resp.get("Payload")
            try:
                parsed = json.loads(raw.read().decode("utf-8")) if raw is not None else None
            except Exception:  # noqa: BLE001
                parsed = None
            if not resp.get("FunctionError"):
                if not isinstance(parsed, dict) or parsed.get("decision") not in (
                    "continue",
                    "rerun",
                ):
                    raise _table_failure(table, point, "the answer has no decision")
                return parsed
            error_type = parsed.get("errorType") if isinstance(parsed, dict) else None
            message = parsed.get("errorMessage") if isinstance(parsed, dict) else None
            why = f"{error_type or 'Unhandled'}: {message or ''}".strip()
            refused = error_type in _REFUSED_TABLE_ERRORS
            recorded = error_type in _RECORDED_TABLE_ERRORS
            transient = error_type in _TRANSIENT_TABLE_ERRORS
        logger.warning(
            "Routing table %s at %s, attempt %d of %d: %s",
            table["tableId"],
            point,
            attempt,
            _TABLE_ATTEMPTS,
            why,
        )
        if not transient or attempt == _TABLE_ATTEMPTS:
            break
        wait = _table_wait(attempt)
        left = _seconds_left(context)
        if left is not None and left - wait < _TABLE_RETRY_RESERVE_SECONDS:
            why = f"{why} (tried {attempt} times; no time is left to try again)"
            break
        time.sleep(wait)
    raise _table_failure(table, point, why, refused=refused, recorded=recorded)


def _table_document(
    answer: Dict[str, Any],
    current: Any,
    table: Dict[str, Any],
    point: Any,
    *,
    required: bool = False,
) -> Any:
    """The document the run goes on with after a table that answered continue.

    The Review Routing function returns the document with the call's usage on it
    (``Routing``), so the cost of a table that changes nothing is on the document
    as a rerun's is. After an ``override`` outcome it also carries the settings of
    the steps still to run (``config_overrides``). It is taken as a hook's
    ``updatedDocument`` is (:func:`_resolve_updated_document`: the identity
    checked, the profile, the revision and the run's fields held), as an entry of
    kind ``routing_table``: the run's overrides are the ones the function
    returned, where a Lambda hook's are held (``_OVERRIDES_EXEMPT_KINDS``).

    An answer with none, or one that is refused, keeps the document as it was:
    only the usage is lost. With ``required`` (an ``override`` outcome, whose
    settings would be lost with it) it raises the table's ``HookFatalError``
    instead, as a table fails closed.
    """
    returned = answer.get("document")
    if not isinstance(returned, dict):
        if required:
            raise _table_failure(table, str(point), "the answer carries no document")
        return current
    taken, reason = _resolve_updated_document(
        {"result": {_UPDATED_DOC_KEY: returned}},
        current,
        {
            "featureId": table["featureId"],
            "kind": _TABLE_ENTRY,
            "allowDocumentUpdate": True,
        },
        str(point),
    )
    if taken is None:
        if required:
            raise _table_failure(
                table, str(point), f"the document it returned is refused: {reason}"
            )
        logger.warning(
            "Kept the document as it was after routing table %s at %s: %s",
            table["tableId"],
            point,
            reason,
        )
        return current
    return taken


def _noop(point: Any, document: Any, version: Optional[str] = None) -> Dict[str, Any]:
    """An empty dispatch result.

    Carries halt=False AND the inbound document unchanged, so both state-machine
    reads — $.HookResults.<point>.Payload.halt (the Choice) and
    ...Payload.document (the Apply Pass state) — resolve unconditionally, even
    when no hook is registered or the point is unknown.

    `version` is echoed as `configVersion` when a version WAS resolved, so the
    execution history distinguishes "the active version has no hooks here" from
    "we resolved the wrong version and found none" — `invoked: 0` alone cannot
    (issue #599). Omitted entirely when resolution never happened (unknown hook
    point, no configuration table), since there is no version to report.
    """
    out: Dict[str, Any] = {
        "hookPoint": point,
        "invoked": 0,
        "halt": False,
        "document": document,
        "results": [],
    }
    if version is not None:
        out["configVersion"] = version
    return out


def _run_fields(execution_input: Any) -> Dict[str, Any]:
    """What a hook is told about the run it is called in.

    Read from the ``runPlan`` of the execution input the state machine passes as
    ``executionInput``: the kind of run, the step it started at, and whether a
    reviewer has been through the document. A run with no plan (its sender wrote
    none, or it started under a definition that does not pass its input) is
    ``unplanned``, from the ``beginning``, and not reviewed. The execution input
    itself is not forwarded to a hook.
    """
    plan = execution_input.get("runPlan") if isinstance(execution_input, dict) else None
    if not isinstance(plan, dict):
        plan = {}
    return {
        "runKind": plan.get("kind") or "unplanned",
        "startStep": plan.get("startStep") or "beginning",
        "reviewed": plan.get("reviewed") is True,
    }


def _policy_check(
    table: Any, point: str, version: Optional[str], event: Dict[str, Any]
) -> Dict[str, Any]:
    """Answer one question for the state machine: does a gate live at `point`?

    Invoked (with ``policyCheck: true``) only from the ``States.ALL`` catcher of a
    post-step hook state, i.e. after the dispatch itself timed out, crashed or
    could not read its configuration. In that state nothing says whether the
    hooks ran, so the state machine needs to know whether any of them had
    declared ``onError: fail``: if one did, the document must not go on as
    though it had passed (a PII tokenizer at ``postOcr`` is the case that makes
    this a disclosure rather than an inconvenience); if none did, routing
    forward is the documented fail-open behaviour for an observer.

    Reads strictly. A failure here propagates, the policy-check state retries it,
    and exhausting the retries fails the execution: with the configuration
    unreadable twice, assuming no gate was configured is the one answer that
    can be wrong in the dangerous direction.

    The inbound ``document`` is echoed unchanged, so the forward route can pass
    through the point's ``Apply<Point>HookDocument`` state exactly as a hook
    run that changed nothing would, and ``dispatchError`` (the error the hook
    state caught) is echoed so the execution history keeps it.
    """
    if not version:
        # A version that cannot be named is not "no gate configured": that is the
        # one answer that can be wrong in the dangerous direction.
        raise HookConfigUnreadable("No configuration version could be resolved")
    hooks = _read_hooks_from_config(
        table, version, point, strict=True, document=event.get("document")
    )
    gating = [h["featureId"] for h in hooks if h["onError"] == "fail"]
    if gating:
        logger.error(
            "Dispatch at %s did not complete and hooks %s declare onError=fail; "
            "the execution will fail closed",
            point,
            gating,
        )
    return {
        "hookPoint": point,
        "policyCheck": True,
        "configVersion": version,
        "failClosed": bool(gating),
        "failClosedHooks": gating,
        "dispatchError": event.get("dispatchError"),
        "document": event.get("document"),
    }


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    point = event.get("hookPoint")
    inbound_document = event.get("document")
    policy_check = event.get("policyCheck") is True
    if point not in _HOOK_TO_STEP:
        if policy_check:
            # A policy check must answer; a no-op carries no failClosed, which
            # the Choice reads as "no gate".
            raise HookConfigUnreadable(f"Unknown hookPoint {point!r} in a policy check")
        logger.warning("Unknown hookPoint=%s — returning empty result", point)
        return _noop(point, inbound_document)
    if not _CONFIG_TABLE:
        if policy_check:
            raise HookConfigUnreadable("CONFIGURATION_TABLE_NAME is not set")
        logger.info("CONFIGURATION_TABLE_NAME not set — no hooks dispatched")
        return _noop(point, inbound_document)

    table = _dynamodb.Table(_CONFIG_TABLE)
    document = inbound_document or {}
    pinned = document.get("config_version") if isinstance(document, dict) else None
    # Strict: a failed read raises HookConfigUnreadable rather than reading as
    # "no hooks", so an `onError: fail` gate cannot be skipped by a read error.
    version = _resolve_active_version(table, pinned, strict=True)
    if policy_check:
        return _policy_check(table, point, version, event)
    if not version:
        # As in the policy check: a version that cannot be named is not "no hooks
        # registered", so a declared `onError: fail` gate is not skipped.
        raise HookConfigUnreadable("No configuration version could be resolved")

    hooks = _read_hooks_from_config(
        table, version, point, strict=True, document=document
    )

    # `preprocessing` is the only point ahead of the BDA/pipeline routing Choice,
    # so it is the only one guaranteed to run whichever branch this document
    # takes — which makes it the one place that can report hooks registered at a
    # point the chosen branch never reaches (#982). Recorded on the result (and so
    # in $.HookResults in the execution history), not only in CloudWatch: a log
    # line is not something an operator finds when the question is "did my gate
    # run?".
    #
    # The audit needs sections this point's own read does not cover, so it costs
    # one extra GetItem — once per document, at one of seven hook points, on a row
    # this dispatcher already reads at each of them.
    unreachable: List[Dict[str, Any]] = []
    if point == "preprocessing":
        unreachable = _unreachable_hook_report(
            _load_config_payload(table, version), document
        )
        for entry in unreachable:
            logger.warning("%s", entry["message"])

    if not hooks:
        logger.info("No hooks registered for %s in Config#%s", point, version)
        out = _noop(point, inbound_document, version)
        if unreachable:
            out["unreachableHooks"] = unreachable
        return out

    # Surface the preprocessing step in the document's visible status (the
    # generic RUNNING otherwise persists for the whole — possibly long —
    # redaction pass). Only when a hook will actually run.
    if point == "preprocessing":
        _set_preprocessing_status(document)

    results: List[Dict[str, Any]] = []
    # The document threaded through the chain. Each hook sees the OUTPUT of the
    # previous hook at this point (not the original), so hooks compose; and this
    # is what the dispatcher hands back for the next workflow step.
    current_document: Any = inbound_document
    updated_by: List[str] = []
    run_fields = _run_fields(event.get("executionInput"))
    # The results of the document's current processing, read from the review
    # table now (never carried in the run), and only for a document that names
    # some: every other hook event is unchanged.
    # A read that still fails after its retries counts as each hook failing
    # (below), so a hook's own onError policy decides: a `fail` gate fails the
    # run rather than being skipped by the state's catch-all.
    review_fields, review_error = review_result_fields_or_error(
        inbound_document,
        table_factory=lambda: _dynamodb.Table(_HITL_TABLE),
        s3=_s3,
        working_bucket=_WORKING_BUCKET,
        table_name=_HITL_TABLE,
    )
    # Set when a routing table answers `rerun`: the run ends after this point.
    routing: Optional[Dict[str, Any]] = None
    # Set by a hook that failed with onError=skip-remaining. The Lambda hooks
    # after it are skipped; a routing table still runs, as the profile's
    # routing does not depend on a hook's policy.
    skipping = False
    for h in hooks:
        if skipping and h.get("kind") != _TABLE_ENTRY:
            continue
        if h.get("kind") == _TABLE_ENTRY:
            try:
                answer = _invoke_table(
                    h,
                    event,
                    str(point),
                    current_document,
                    _prior_hook_results(event.get("hookResults"), str(point), results),
                    context,
                )
                if answer["decision"] == "rerun" and (
                    not isinstance(answer.get("document"), dict)
                    or not isinstance(answer.get("rerun"), dict)
                ):
                    raise _table_failure(
                        h, str(point), "a rerun answer carries no document or request"
                    )
            except HookFatalError as failure:
                _record_table_failure(current_document, h, failure)
                raise
            decided: Dict[str, Any] = {
                "decision": answer["decision"],
                "reason": answer.get("reason"),
                "rule_id": answer.get("rule_id"),
            }
            entry: Dict[str, Any] = {
                "featureId": h["featureId"],
                "routingTable": h["tableId"],
                "ok": True,
                # The decision only: never a value the table read or set.
                "result": decided,
            }
            results.append(entry)
            if answer["decision"] == "rerun":
                routing = {
                    "decision": "rerun",
                    "stage": h["stage"],
                    "table_id": h["tableId"],
                    "rule_id": answer.get("rule_id"),
                    "reason": answer.get("reason"),
                    "document": answer["document"],
                    "rerun": answer["rerun"],
                }
                logger.info(
                    "Routing table %s at %s runs the document again; the entries "
                    "after it do not run",
                    h["tableId"],
                    point,
                )
                break
            keys = answer.get("override_keys")
            if isinstance(keys, list) and keys:
                # An override outcome: the settings of the steps still to run
                # changed, and the document that carries them goes on. Its keys
                # are recorded; the values stay in the document.
                decided["override_keys"] = [str(key) for key in keys]
                try:
                    current_document = _table_document(
                        answer, current_document, h, point, required=True
                    )
                except HookFatalError as failure:
                    _record_table_failure(current_document, h, failure)
                    raise
                updated_by.append(h["featureId"])
                entry["documentUpdated"] = True
                logger.info(
                    "Routing table %s at %s changed settings of later steps: %s",
                    h["tableId"],
                    point,
                    ",".join(decided["override_keys"]),
                )
                continue
            current_document = _table_document(answer, current_document, h, point)
            continue
        # Provide args both as the raw list and a flattened {key: value} map for
        # hook convenience. Values are strings; the hook parses as needed.
        args_list = h.get("args") or []
        args_map = {
            str(a["key"]): a.get("value")
            for a in args_list
            if isinstance(a, dict) and "key" in a
        }
        payload = {
            "hookPoint": point,
            "featureId": h["featureId"],
            "document": current_document,
            "section": event.get("section"),
            "executionArn": event.get("executionArn"),
            "args": args_list,
            "argsMap": args_map,
            **run_fields,
            **review_fields,
        }
        if review_error:
            # Not invoked: a hook told nothing about results it is owed would act
            # on an incomplete picture.
            r = {
                "featureId": h["featureId"],
                "arn": h["arn"],
                "ok": False,
                "error": review_error,
            }
        else:
            r = _invoke_hook(h, payload)
        if h.get("onErrorInvalid") is not None:
            # Visible in $.HookResults.<point> in the execution history, so the
            # disagreement between what the config declares and what the
            # dispatcher acted on is on the record and not only in CloudWatch.
            r["onErrorInvalid"] = h["onErrorInvalid"]
        results.append(r)

        if r["ok"]:
            updated, reason = _resolve_updated_document(
                r, current_document, h, str(point)
            )
            if updated is not None:
                logger.info(
                    "Hook %s returned an updated document for %s", h["featureId"], point
                )
                current_document = updated
                updated_by.append(h["featureId"])
                # Record WHAT the workflow will consume, not the (possibly
                # multi-MB) inline dict the hook returned, keeping the SFN
                # execution history readable.
                r["result"] = {
                    k: v for k, v in r["result"].items() if k != _UPDATED_DOC_KEY
                }
                r["documentUpdated"] = True
            elif reason:
                # Refused: keep the previous document (degrade to passive) and
                # surface why in the execution history.
                logger.warning(
                    "Rejected document update from hook %s at %s: %s",
                    h["featureId"],
                    point,
                    reason,
                )
                r["documentUpdateRejected"] = reason

        if not r["ok"] and h["onError"] == "fail":
            # HookFatalError, NOT a bare RuntimeError: every post-step hook state
            # catches States.ALL (now routed to the point's policy step, so a fault
            # in a hook that only observes does not discard an otherwise-good
            # document), and a bare error there swallowed this policy whole — the
            # pipeline continued as though the hook had succeeded
            # (#919). The states now catch this name FIRST, ahead of States.ALL,
            # and route to a terminal Fail state. The name is load-bearing: it is
            # the `errorType` Step Functions matches, and it is spelled in
            # statemachine/workflow.asl.json.
            raise HookFatalError(
                f"Pipeline hook {h['featureId']} at {point} failed and onError=fail: {r.get('error')}"
            )
        if not r["ok"] and h["onError"] == "skip-remaining":
            logger.warning(
                "Hook %s reported failure with onError=skip-remaining; skipping the "
                "hooks after it",
                h["featureId"],
            )
            skipping = True

    # Aggregate a top-level `halt` flag so the state machine's post-hook
    # Choice can read a STABLE path ($.HookResults.<point>.Payload.halt)
    # without indexing into a possibly-empty results array (JSONPath can't
    # do that safely). Any successful hook returning result.halt == true
    # halts the workflow. Used by the preprocessing hook to short-circuit a
    # document whose only purpose was to spawn a redacted copy.
    #
    # Only honored where the workflow can actually act on it. At
    # `postprocessing` the document is finished and there is nothing left to
    # skip, so a `halt` there is reported under `haltIgnored` rather than
    # returned as a `halt` the state machine would not read anyway — the
    # difference between "asked and ignored" and "never asked" is worth having
    # in the execution history.
    halt_requested = any(
        r.get("ok")
        and isinstance(r.get("result"), dict)
        and r["result"].get("halt") is True
        for r in results
    )
    halt = halt_requested and point in _HALT_CAPABLE_POINTS
    if halt_requested and not halt:
        logger.warning(
            "Hook at %s requested halt, which is not supported at this point "
            "(the document is already finished); continuing",
            point,
        )
    out: Dict[str, Any] = {
        "hookPoint": point,
        "configVersion": version,
        "invoked": len(results),
        "halt": halt,
        # Always present. Equals the inbound document unless a hook returned a
        # validated `updatedDocument`. The state machine's Apply<Point>Hook-
        # Document Pass state copies this into the path the next step reads.
        "document": current_document,
        "documentUpdatedBy": updated_by,
        "results": results,
    }
    if halt_requested and not halt:
        out["haltIgnored"] = True
    if unreachable:
        out["unreachableHooks"] = unreachable
    if routing is not None:
        out["routing"] = routing
    return out
