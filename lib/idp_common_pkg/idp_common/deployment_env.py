# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Deployment values bound to one call rather than to the process.

A Lambda serves one stack, so it reads its configuration table, its configuration
bucket and its Region from its environment, and that is correct there. The SDK, the
CLI, a notebook or the MCP server can serve several stacks, or one stack in several
Regions, from one process, and two of those calls can run at once on different
threads. A process-wide environment variable cannot carry a per-call value in that
setting: one call's write lands under the other call's reads.

``deployment_scope`` binds the values for the current thread (or asyncio task) only,
through a :class:`contextvars.ContextVar`, and :func:`getenv` is what the library's
readers call instead of ``os.environ.get`` for the variables in
:data:`SCOPED_VARIABLES`. Inside a scope a bound value wins, including a bound empty
value, which means "this stack has none" and must not fall through to whatever the
environment holds for another stack. Outside a scope ``getenv`` is
``os.environ.get``, so a Lambda behaves exactly as it did.

A thread started inside a scope does not inherit it (Python starts a thread with an
empty context), so a library pool that reads these values must capture them before
it fans out, as ``ConfigurationManager`` does by holding its table, bucket and Region
on the instance. A task, ``asyncio.to_thread`` and ``contextvars.copy_context().run``
do carry it, which is how the agents' tools see the SDK chat's binding: Strands
runs a tool with a copy of the context that invoked it.

The agents of Agent Companion Chat read more than the configuration values: the
stack name, tracking and memory tables, lookup function, settings parameter,
Athena database and data retention period among them
(:data:`AGENT_VARIABLES`). The SDK's chat binds all of
them with :func:`agent_scope`, so two stacks chatting in one process each read
their own, and a client their tools build passes ``region_name=bound_region()``.
"""

from __future__ import annotations

import contextvars
import os
from contextlib import contextmanager
from typing import Iterator, Mapping, Optional, overload

#: The variables a scope can bind. The two Region variables are bound together so
#: that ``getenv`` answers the same for either spelling
#: (``regional_models.stack_region`` reads ``AWS_REGION`` first, then
#: ``AWS_DEFAULT_REGION``). A scope does not reach boto3's own Region resolution,
#: which reads ``os.environ``: a client that must use the bound Region is built
#: with ``region_name=bound_region()`` (or ``getenv("AWS_REGION")``) explicitly.
SCOPED_VARIABLES = (
    "CONFIGURATION_TABLE_NAME",
    "CONFIGURATION_BUCKET",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
)

#: The further variables a scope can bind for the agents of Agent Companion Chat,
#: which the SDK's chat (``idp_sdk/_core/chat_processor.py``) binds with
#: :func:`agent_scope` for each step of a turn. A Lambda that runs the agents sets
#: them in its environment, and outside a scope :func:`getenv` reads them there.
AGENT_VARIABLES = (
    "AWS_STACK_NAME",
    "BEDROCK_REGION",
    "TRACKING_TABLE_NAME",
    "LOOKUP_FUNCTION_NAME",
    "SETTINGS_PARAMETER_NAME",
    "ATHENA_DATABASE",
    "ATHENA_OUTPUT_LOCATION",
    "ID_HELPER_CHAT_MEMORY_TABLE",
    "CLOUDWATCH_LOG_GROUP_PREFIX",
    "ENABLE_AGENT_MONITORING",
    "STRANDS_LOG_LEVEL",
    "DATA_RETENTION_DAYS",
)

#: Every variable :func:`bind_values` accepts.
BINDABLE_VARIABLES = SCOPED_VARIABLES + AGENT_VARIABLES

_BOUND: contextvars.ContextVar[Optional[Mapping[str, str]]] = contextvars.ContextVar(
    "idp_common_deployment_env", default=None
)


@overload
def getenv(name: str) -> Optional[str]: ...


@overload
def getenv(name: str, default: str) -> str: ...


@overload
def getenv(name: str, default: Optional[str]) -> Optional[str]: ...


def getenv(name: str, default: Optional[str] = None) -> Optional[str]:
    """``name`` as the current scope binds it, else as the environment holds it."""
    bound = _BOUND.get()
    if bound is not None and name in bound:
        return bound[name]
    return os.environ.get(name, default)


def bound_region() -> Optional[str]:
    """The Region the current scope binds, or ``None`` outside a scope.

    For a client builder whose ``region=None`` means "let boto3 resolve it": inside
    a scope it is this value, and outside one it stays ``None``, so a Lambda's
    resolution is unchanged.
    """
    bound = _BOUND.get()
    if bound is None:
        return None
    return bound.get("AWS_REGION") or None


def bind(
    *,
    configuration_table: str,
    configuration_bucket: Optional[str] = None,
    region: Optional[str] = None,
) -> contextvars.Token:
    """Bind one stack's values in the current context and return the reset token.

    ``configuration_bucket`` is always bound, as ``""`` when the stack has none, so
    a bucket another stack left in the environment is never read for this one.
    ``region`` is bound only when known; with none, the Region variables are read
    from the environment as before. Each bind replaces the whole binding, so a
    bind with no Region inside an outer scope does not keep the outer scope's
    Region either.
    """
    values = {
        "CONFIGURATION_TABLE_NAME": configuration_table,
        "CONFIGURATION_BUCKET": configuration_bucket or "",
    }
    if region:
        values["AWS_REGION"] = region
        values["AWS_DEFAULT_REGION"] = region
    return _BOUND.set(values)


def bind_values(values: Mapping[str, Optional[str]]) -> contextvars.Token:
    """Bind ``values`` (names from :data:`BINDABLE_VARIABLES`) as the whole binding.

    For a caller that binds more than the configuration values :func:`bind`
    takes, the SDK's chat binding a stack's agent values. A name bound to ``""``
    means "this stack has none" and does not fall through to the environment; a
    name left out (or given as ``None``) is read from the environment. ``AWS_REGION`` and
    ``AWS_DEFAULT_REGION`` are bound together: either one given binds both.
    Returns the token for :func:`reset`.
    """
    unknown = sorted(set(values) - set(BINDABLE_VARIABLES))
    if unknown:
        raise ValueError(f"not a deployment variable: {', '.join(unknown)}")
    bound = {name: str(value) for name, value in values.items() if value is not None}
    region = bound.get("AWS_REGION") or bound.get("AWS_DEFAULT_REGION")
    if region:
        bound["AWS_REGION"] = region
        bound["AWS_DEFAULT_REGION"] = region
    return _BOUND.set(bound)


@contextmanager
def agent_scope(values: Mapping[str, Optional[str]]) -> Iterator[None]:
    """Bind ``values`` (see :func:`bind_values`) for the duration of the block."""
    token = bind_values(values)
    try:
        yield
    finally:
        reset(token)


def reset(token: contextvars.Token) -> None:
    """Undo the :func:`bind` that returned ``token``."""
    _BOUND.reset(token)


def current() -> Optional[Mapping[str, str]]:
    """The current context's binding, to hand to :func:`restored` on another thread."""
    return _BOUND.get()


@contextmanager
def restored(binding: Optional[Mapping[str, str]]) -> Iterator[None]:
    """Run the block under ``binding`` (from :func:`current`), then put back what was.

    A worker thread starts with an empty context, so a pool that must read the
    caller's binding captures it with :func:`current` on the calling thread and
    enters this in each task.
    """
    token = _BOUND.set(binding)
    try:
        yield
    finally:
        _BOUND.reset(token)


@contextmanager
def isolated() -> Iterator[None]:
    """Undo, when the block ends, anything bound inside it.

    For an operation that binds its stack's values part-way through (the SDK's
    configuration operations do, once they have looked the stack up): its caller's
    binding is what it was before the call.
    """
    with restored(_BOUND.get()):
        yield


def clear() -> None:
    """Drop any binding in the current context, so ``getenv`` reads the environment.

    For a test harness that runs code which binds in the harness's own context
    (a private SDK helper driven directly, or a CLI command run in-process).
    """
    _BOUND.set(None)


@contextmanager
def deployment_scope(
    *,
    configuration_table: str,
    configuration_bucket: Optional[str] = None,
    region: Optional[str] = None,
) -> Iterator[None]:
    """Bind one stack's values for the duration of the ``with`` block."""
    token = bind(
        configuration_table=configuration_table,
        configuration_bucket=configuration_bucket,
        region=region,
    )
    try:
        yield
    finally:
        reset(token)
