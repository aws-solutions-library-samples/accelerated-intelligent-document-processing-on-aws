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
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, List, Mapping, Optional

from idp_common import document_scope, testrun_documents

logger = logging.getLogger(__name__)

_CALLER_CLAIMS: ContextVar[Optional[Mapping[str, Any]]] = ContextVar(
    "idp_agent_caller_claims", default=None
)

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
def caller_scope(claims: Optional[Mapping[str, Any]]) -> Iterator[None]:
    """Record ``claims`` as the caller of every agent tool run inside the block."""
    token = _CALLER_CLAIMS.set(dict(claims) if claims is not None else None)
    try:
        yield
    finally:
        _CALLER_CLAIMS.reset(token)


def current_claims() -> Mapping[str, Any]:
    """The recorded caller's claims, or a refusal when no caller was recorded."""
    claims = _CALLER_CLAIMS.get()
    if claims is None:
        logger.warning(
            "Denied an agent tool call: the turn carries no verified caller, so "
            "no per-user limit can be applied to it."
        )
        raise PermissionError(document_scope.REFUSAL)
    return claims


def _dynamodb():
    import boto3

    return boto3.resource("dynamodb")


def _tracking_table():
    name = os.environ.get("TRACKING_TABLE_NAME", "")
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
    no Test Studio group. ``item`` is the document's tracking row when the tool has
    already read it (``None`` for no row), so it is not read twice.
    """
    claims = current_claims()
    scope = caller_config_scope(claims)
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
    claims = current_claims()
    groups = document_scope.caller_groups(claims)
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
    document_scope.refuse_if_scoped(caller_config_scope(claims), operation=operation)


def authorize_profile(config_version: Optional[str]) -> None:
    """Refuse unless the recorded caller's scope allows the profile named."""
    claims = current_claims()
    document_scope.assert_profile_in_scope(
        caller_config_scope(claims), config_version, what="configuration"
    )
