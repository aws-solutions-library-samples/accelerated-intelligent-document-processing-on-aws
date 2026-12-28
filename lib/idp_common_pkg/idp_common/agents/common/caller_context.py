# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The signed-in user an agent turn is answering, and the limits their tools apply.

An agent's tools run with the processor's service role, which can read every
document, log group and trace in the stack. A tool that answers a user's question
must still answer it within that user's authority, the same as the REST API
operation that would return the same data: the caller's configuration-profile scope
(``allowedConfigVersions``), the rule that a Test Studio run's documents are not
shown to a role without Test Studio, and the group floor on reads that return rows
across every document.

The processor that runs a turn records the caller's verified claims with
:func:`caller_scope` around the whole agent run, and each tool reads them back with
the ``authorize_*`` functions here. The checks are the shared ones in
:mod:`idp_common.document_scope` and :mod:`idp_common.config_scope`; nothing here
restates them.

**A turn with no recorded caller is refused** by every ``authorize_*`` function.
The claims come only from the invoking transport (the REST resolver's verified
claims, or the streaming endpoint's verified ID token), never from the request body
or from text the model produced, so "no caller" means the processor was not told
who is asking, and a tool cannot then decide what that person may see.

The claims are held in a :class:`contextvars.ContextVar`. Strands runs a tool in a
worker thread with a copy of the invoking context, and an orchestrator's sub-agents
run inside the orchestrator's tool calls, so every tool of a turn reads the value
set for that turn and nothing set for another.

Two callers are recorded differently. The MCP ``search`` tool's caller is resolved by
the gateway interceptor, which signs the groups and scope it resolved, so that tool
records both with ``caller_scope(claims, config_scope=...)`` instead of having the
scope looked up a second time. And the SDK's chat and ``idp-cli chat`` run in the
operator's own process with the operator's own AWS credentials, which can already
read everything the tools read; they record that with :func:`operator_scope`, under
which no per-user limit applies. Nothing that serves a signed-in user may use
:func:`operator_scope`, and ``tests/unit/agents/analytics/test_query_scope.py``
fails if any other file does.
"""

from __future__ import annotations

import functools
import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Tuple,
    TypeVar,
)

from idp_common import deployment_env, document_scope, stack_traces, testrun_documents
from idp_common.config_scope import normalize_scope
from idp_common.dynamodb.service import ITEM_TYPE_TEST_DOCUMENT, ITEM_TYPE_TEST_RUN

logger = logging.getLogger(__name__)

#: ``config_scope`` not given: the scope is looked up from the claims when needed.
_LOOK_UP = object()


@dataclass(frozen=True)
class _RecordedCaller:
    claims: Mapping[str, Any]
    config_scope: Any = _LOOK_UP
    operator: bool = False


_CALLER: ContextVar[Optional[_RecordedCaller]] = ContextVar(
    "idp_agent_caller", default=None
)

#: The tracking-table index whose hash key is ``ItemType``, and the two values of it
#: that are Test Studio's: a run's own record, and a document a run submitted. The
#: values are the ones the tracking-table writer defines, so the two cannot drift.
TYPE_DATE_INDEX = "TypeDateIndex"
TEST_RUN_ITEM_TYPE = ITEM_TYPE_TEST_RUN
TEST_DOCUMENT_ITEM_TYPE = ITEM_TYPE_TEST_DOCUMENT

# Per-container cache of resolved scopes, as the resolvers keep; only successful
# lookups are stored (see config_scope.resolve_allowed_config_versions).
_SCOPE_CACHE: Dict[str, Any] = {}

#: The groups that may run a read returning rows across every document of the
#: stack: the same floor ``listDocumentsDateHour`` and ``listDocumentsDateShard``
#: carry, because such a read includes Test Studio run documents and cannot leave
#: them out.
STACK_WIDE_READ_GROUPS = testrun_documents.TEST_STUDIO_GROUPS


def caller_claims_from_identity(identity: Any) -> Optional[Mapping[str, Any]]:
    """The claims in an invoke event's ``identity``, or ``None`` when it has none."""
    if not isinstance(identity, Mapping):
        return None
    claims = identity.get("claims")
    return claims if isinstance(claims, Mapping) else None


@contextmanager
def caller_scope(
    claims: Optional[Mapping[str, Any]], *, config_scope: Any = _LOOK_UP
) -> Iterator[None]:
    """Record ``claims`` as the caller of every agent tool run inside the block.

    ``config_scope`` is the caller's already-resolved profile scope (``None`` for
    unrestricted), for a transport that resolved and verified it itself; without
    it the scope is looked up from the claims, failing closed.
    """
    record = _RecordedCaller(dict(claims), config_scope) if claims is not None else None
    token = _CALLER.set(record)
    try:
        yield
    finally:
        _CALLER.reset(token)


@contextmanager
def operator_scope() -> Iterator[None]:
    """Record that the tools of this block run for the operator of this process.

    For the SDK's chat, ``idp-cli chat`` and the agent scripts under
    ``manual_tests/agents``, which run with the operator's own AWS credentials: the
    tools read nothing those credentials could not, so no per-user limit applies.
    Never for a turn that answers a signed-in user.
    """
    token = _CALLER.set(
        _RecordedCaller({}, config_scope=None, operator=True)  # unrestricted
    )
    try:
        yield
    finally:
        _CALLER.reset(token)


def _recorded() -> _RecordedCaller:
    record = _CALLER.get()
    if record is None:
        logger.warning(
            "Denied an agent tool call: the turn carries no verified caller, so "
            "no per-user limit can be applied to it."
        )
        raise PermissionError(document_scope.REFUSAL)
    return record


def current_claims() -> Mapping[str, Any]:
    """The recorded caller's claims, or a refusal when no caller was recorded."""
    return _recorded().claims


def _current_config_scope(record: _RecordedCaller) -> Optional[List[str]]:
    if record.operator:
        return None
    if record.config_scope is not _LOOK_UP:
        # Read as config_scope reads a stored scope: empty is unrestricted.
        return normalize_scope(record.config_scope)
    return caller_config_scope(record.claims)


def _dynamodb():
    import boto3

    return boto3.resource("dynamodb", region_name=deployment_env.bound_region())


def _tracking_table():
    name = deployment_env.getenv("TRACKING_TABLE_NAME", "")
    if not name:
        raise RuntimeError("TRACKING_TABLE_NAME is not configured")
    return _dynamodb().Table(name)  # type: ignore[attr-defined]


def caller_config_scope(claims: Mapping[str, Any]) -> Optional[List[str]]:
    """The caller's profile scope (``None`` = unrestricted), or a refusal."""
    return document_scope.resolve_caller_scope(
        claims,
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=_dynamodb,
        cache=_SCOPE_CACHE,
    )


def authorize_document(object_key: str, item: Any = document_scope.ABSENT) -> None:
    """Refuse unless the recorded caller may read the document ``object_key``.

    The two checks ``getDocument`` applies: the document's profile must be in the
    caller's scope, and a Test Studio run's document is refused to a caller with
    no Test Studio group. A key no document is tracked under is refused to both
    kinds of caller too, so a tool answers it as ``getDocument`` does. ``item`` is
    the document's tracking row when the tool has already read it (``None`` for no
    row), so it is not read twice.
    """
    record = _recorded()
    if record.operator:
        return
    claims = record.claims
    scope = _current_config_scope(record)
    if scope is not None:
        if item is document_scope.ABSENT:
            document_scope.assert_document_in_scope(
                object_key, scope, tracking_table=_tracking_table
            )
        else:
            document_scope.assert_document_in_scope(
                object_key,
                scope,
                config_version_of=lambda _key: document_scope.config_version_of_item(
                    item
                ),
            )
    document_scope.assert_not_hidden_test_run_document(
        claims, object_key, tracking_table=_tracking_table, item=item
    )


def authorize_stack_wide_read(operation: str) -> None:
    """Refuse a read across every document of the stack to a caller not allowed it.

    The rule the raw date-partition listings apply: such a read returns rows for
    every document whatever its profile, Test Studio run documents included, so it
    is for the groups that have Test Studio and is refused to any caller with a
    configuration scope.
    """
    record = _recorded()
    if record.operator:
        return
    groups = document_scope.caller_groups(record.claims)
    if not any(group in STACK_WIDE_READ_GROUPS for group in groups):
        logger.warning(
            "Denied %s: it reads across every document of the stack, which needs "
            "one of the groups %s.",
            operation,
            ", ".join(STACK_WIDE_READ_GROUPS),
        )
        raise PermissionError(
            f"Unauthorized: {operation} reads across every document and is "
            f"available to the {', '.join(STACK_WIDE_READ_GROUPS)} groups only."
        )
    document_scope.refuse_if_scoped(_current_config_scope(record), operation=operation)


def caller_sees_stack_traces() -> bool:
    """Whether the recorded caller is shown the stack traces of the processing
    functions: an Admin, or the operator of this process. ``False`` when no caller
    was recorded."""
    record = _CALLER.get()
    if record is None:
        return False
    if record.operator:
        return True
    return stack_traces.may_see_stack_traces(
        document_scope.caller_groups(record.claims)
    )


_Tool = TypeVar("_Tool", bound=Callable[..., Any])


def withholds_stack_traces(function: _Tool) -> _Tool:
    """Apply ``getStepFunctionExecution``'s stack-trace rule to a tool's result.

    For a caller who is not an Admin, every stack frame and traceback member is
    removed from the result (:func:`idp_common.stack_traces.withhold_stack_traces`),
    so a tool that returns log lines, execution history or trace data shows that
    caller what the flow viewer shows them: the error type and message of every
    failure, without the source files, line numbers and libraries of the frames.
    Put it below ``@tool``, so the tool's signature and description are the
    function's own.
    """

    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = function(*args, **kwargs)
        if caller_sees_stack_traces():
            return result
        return stack_traces.withhold_stack_traces(result)

    return wrapper  # type: ignore[return-value]


def profile_writer() -> Dict[str, Any]:
    """The recorded caller's authority to write a profile, as a generation job's
    ``writer`` (:func:`idp_common.config.profile_writer.writer_decision`).

    An Admin and the operator of this process are Admins; anyone else carries their
    resolved scope. Refuses, as every ``authorize_*`` function does, when no caller
    was recorded or the scope cannot be resolved.
    """
    from idp_common.config.profile_writer import writer_decision

    record = _recorded()
    if record.operator or document_scope.is_unscoped_caller(record.claims):
        return writer_decision(admin=True, scope=None)
    return writer_decision(admin=False, scope=_current_config_scope(record))


def authorize_profile(config_version: Optional[str]) -> None:
    """Refuse unless the recorded caller's scope allows the profile named."""
    record = _recorded()
    document_scope.assert_profile_in_scope(
        _current_config_scope(record), config_version, what="configuration"
    )


@dataclass(frozen=True)
class ReportingLimits:
    """What the recorded caller may read of the reporting database.

    ``config_scope`` is the caller's ``allowedConfigVersions`` (``None`` for
    unrestricted). ``hide_test_runs`` is true for a caller holding none of the
    groups that have Test Studio, whose queries must leave out the rows of the
    documents Test Studio runs submitted.
    """

    config_scope: Optional[List[str]]
    hide_test_runs: bool

    @property
    def unrestricted(self) -> bool:
        return self.config_scope is None and not self.hide_test_runs


def reporting_limits() -> ReportingLimits:
    """The recorded caller's limits on the reporting database, or a refusal.

    Refuses, as every ``authorize_*`` function does, when no caller was recorded or
    the caller's scope cannot be resolved.
    """
    record = _recorded()
    if record.operator:
        return ReportingLimits(config_scope=None, hide_test_runs=False)
    scope = _current_config_scope(record)
    groups = document_scope.caller_groups(record.claims)
    return ReportingLimits(
        config_scope=None if scope is None else list(scope),
        hide_test_runs=not testrun_documents.may_read_test_run_documents(groups),
    )


def _item_type_keys(table: Any, item_type: str) -> List[str]:
    """Every ``PK`` the tracking table's ``TypeDateIndex`` holds under ``item_type``.

    A read failure propagates: the caller refuses the query, because reading a
    failure as "no such rows" would show what it exists to hide.
    """
    from boto3.dynamodb.conditions import Key

    kwargs: Dict[str, Any] = {
        "IndexName": TYPE_DATE_INDEX,
        "KeyConditionExpression": Key("ItemType").eq(item_type),
        "ProjectionExpression": "PK",
    }
    keys: List[str] = []
    while True:
        response = table.query(**kwargs)
        keys.extend(str(item.get("PK") or "") for item in response.get("Items", []))
        last = response.get("LastEvaluatedKey")
        if not last:
            return keys
        kwargs["ExclusiveStartKey"] = last


#: The environment variable naming the state machine that backfills the tracking
#: table's index attributes (``ItemType``) after an upgrade.
INDEX_BACKFILL_STATE_MACHINE_ENV = "TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN"

#: How long one container reuses the Test Studio run list. A run started inside
#: this window is not yet left out of a Viewer's queries, so it is kept short.
STUDIO_RUNS_CACHE_TTL_SECONDS = 30.0

# Per-container cache of the run list: (monotonic time read, (run_ids, keys)).
# Only a complete read is stored.
_STUDIO_RUNS_CACHE: Dict[str, Any] = {}


class StudioRunsUnavailable(PermissionError):
    """The Test Studio run list cannot be read completely, so a query that must
    leave Test Studio rows out is refused rather than run without that limit."""


def _sfn():
    import boto3

    return boto3.client("stepfunctions", region_name=deployment_env.bound_region())


def _assert_index_backfill_settled() -> None:
    """Refuse unless the tracking table's index can be read as complete.

    The run list comes from ``TypeDateIndex``, which holds a record only once the
    record carries ``ItemType``. A stack upgraded from a release that did not write
    it gets the attribute from a backfill state machine the upgrade starts and does
    not wait for, so until that run finishes an empty or short read of the index
    means "not backfilled yet", not "no runs". The stack records the backfill only
    as that state machine's executions, so this reads the newest one: still
    running, or ended in anything but success, refuses. No execution at all means
    no backfill was ever needed (a stack created with the attribute) or the last
    one is past Step Functions' execution retention, long finished.
    """
    arn = os.environ.get(INDEX_BACKFILL_STATE_MACHINE_ENV, "")
    if not arn:
        raise StudioRunsUnavailable(
            "The query was not run: whether the Test Studio run index is complete "
            "cannot be checked on this deployment."
        )
    executions = (
        _sfn().list_executions(stateMachineArn=arn, maxResults=1).get("executions", [])
    )
    if executions and executions[0].get("status") != "SUCCEEDED":
        logger.warning(
            "Denied an analytics query: the tracking index backfill is %s, so the "
            "Test Studio run list may be incomplete.",
            executions[0].get("status"),
        )
        raise StudioRunsUnavailable(
            "The query was not run: the index that lists Test Studio runs is still "
            "being prepared after an upgrade, so Test Studio documents cannot yet "
            "be left out of your results. Try again later."
        )


def studio_run_submissions() -> Tuple[List[str], List[str]]:
    """The Test Studio runs of this stack, and the documents they submitted.

    Returns ``(run_ids, document_keys)``: every run with a ``testrun#<id>`` record,
    and every document tracked as a test-run document whose key is not under one of
    those runs' prefixes. A document under ``<run_id>/`` is recognised by the run
    id, which is the form ``testrun_documents.is_test_run_document`` reads from a
    key; the keys list covers a document the row markers alone identify.

    Refuses with :class:`StudioRunsUnavailable` while the index may be incomplete
    (:func:`_assert_index_backfill_settled`). A complete read is reused for
    :data:`STUDIO_RUNS_CACHE_TTL_SECONDS` within one container.
    """
    import time

    cached = _STUDIO_RUNS_CACHE.get("runs")
    if cached and time.monotonic() - cached[0] < STUDIO_RUNS_CACHE_TTL_SECONDS:
        return cached[1]
    _assert_index_backfill_settled()
    table = _tracking_table()
    run_ids = sorted(
        {
            pk[len(testrun_documents.TEST_RUN_PK_PREFIX) :]
            for pk in _item_type_keys(table, TEST_RUN_ITEM_TYPE)
            if pk.startswith(testrun_documents.TEST_RUN_PK_PREFIX)
        }
        - {""}
    )
    runs = set(run_ids)
    keys = sorted(
        {
            key
            for key in (
                pk[len(document_scope.DOCUMENT_PK_PREFIX) :]
                for pk in _item_type_keys(table, TEST_DOCUMENT_ITEM_TYPE)
                if pk.startswith(document_scope.DOCUMENT_PK_PREFIX)
            )
            if key and testrun_documents.candidate_run_id(key) not in runs
        }
    )
    _STUDIO_RUNS_CACHE["runs"] = (time.monotonic(), (run_ids, keys))
    return run_ids, keys
