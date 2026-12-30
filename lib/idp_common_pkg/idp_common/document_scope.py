# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Configuration-scope checks for operations that act on one document by key.

A document belongs to the Configuration Profile it was processed under — the
``ConfigVersion`` on its tracking row — and a scoped caller may act only on
documents whose profile their ``allowedConfigVersions`` allows. The document-list
resolvers, the object-read path and the chat processor already apply that rule.
This module is the shared form of it for every other operation that takes an
object key: reading the tracking row, the document's versions, its review
actions, deleting it, aborting its workflow, copying it to a baseline.

The rule, which every helper below applies identically:

* **An Admin is unrestricted** and is never looked up, matching every other
  consumer of the scope (``config_scope`` explains why that is the consumer's job).
* **Anyone else is looked up**, failing CLOSED: a scope that cannot be evaluated is
  refused, never read as unrestricted (``ScopeLookupError``). Under
  ``TenantIsolationMode=Strict`` an unscoped caller resolves to a scope that
  matches nothing, so this module refuses them every document without a branch of
  its own.
* **A scoped caller is refused** a document whose profile the scope does not allow,
  a document with no profile recorded, and a key no document is tracked under. The
  three are refused with one message, so the refusal is not an existence oracle.

Every refusal is a ``PermissionError`` with an ``Unauthorized`` prefix, which the
dispatcher maps to HTTP 403, logged at WARNING with a "Denied" verb and no stack
trace, per the API authorization rules. A refusal that decides about the object the
caller named (out of scope, no profile recorded, no such document or test run, a
Test Studio run's document) is ``idp_common.api_adapter.ResourceAccessDenied``, the
subclass the dispatcher labels ``authzControl: "resource"``, and every such branch
raises it, so the label does not say which rule refused. A refusal that is about the
caller or the deployment instead (no verified identity, a scope that cannot be
resolved, an operation a scoped caller cannot use at all) stays a bare
``PermissionError``, labelled ``resolver``.

:func:`refuse_withheld_document` (:func:`assert_not_hidden_test_run_document`
for a caller's claims) is the second, independent rule: a caller holding no group
that has Test Studio (``testrun_documents``) is refused a document a Test Studio run
submitted, and a key no document is tracked under, with the same refusal. Its
decision about a tracked document is
:func:`hides_test_run_document`, for a caller that answers in its own way (a
listing that leaves the document out, a chat that answers as for a missing one),
and :func:`is_test_run_document_key` is the document half alone, for the writers
of a document's evaluation baseline, which refuse a run's document to every role
with :data:`TEST_RUN_BASELINE_REFUSAL`.

This module reads one item per key it is given (``GetItem`` on ``PK = doc#<key>``,
``SK = none``), projected to the profile attributes, and does not walk key prefixes
itself the way the object-read path's ``document_scope`` does. Most callers here
name a document by its own key. The knowledge-base resolver is the exception: it
walks a cited object's key prefixes longest-first and calls
:func:`tracked_config_version` once per candidate, memoised across the answer's
citations, so a key handed in need not be a tracked document.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Iterable, List, Mapping, MutableMapping, Optional

from idp_common import testrun_documents
from idp_common.api_adapter import ResourceAccessDenied
from idp_common.cognito_groups import groups_from_claim
from idp_common.config_scope import (
    SCOPE_CACHE_TTL_SECONDS,
    ScopeLookupError,
    caller_email_from_claims,
    caller_sub_from_claims,
    resolve_allowed_config_versions,
    scope_allows,
)

logger = logging.getLogger(__name__)

# The ``Unauthorized`` prefix is what maps the refusal to a 403 alongside the class.
REFUSAL = "Unauthorized: you are not permitted to act on that document."

# Never configuration-scoped. The same set the object-read path and the
# configuration resolver use; a caller one path serves and another refuses would be
# two enforcements of one rule disagreeing.
UNSCOPED_GROUPS = ("Admin",)

# ``ConfigurationVersion`` is the older spelling, still on rows written before the
# rename. Treating such a row as unstamped would refuse a scoped caller a document
# that is in their scope.
CONFIG_VERSION_ATTRIBUTES = ("ConfigVersion", "ConfigurationVersion")

DOCUMENT_PK_PREFIX = "doc#"
DOCUMENT_SK = "none"

#: Returned in place of a profile when the tracking table has no row for the key.
ABSENT = object()


def caller_claims(event: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    """The verified claims on ``event``, or a refusal when there are none.

    An event with no identity is not an unrestricted caller. A resolver that also
    serves service-to-service invocations must decide that BEFORE calling this
    module, from its own direct-invoke rule, rather than have this module wave an
    absent identity through.
    """
    identity = (event or {}).get("identity")
    claims = identity.get("claims") if isinstance(identity, Mapping) else None
    if not isinstance(claims, Mapping):
        logger.warning(
            "Denied a document operation: the request carries no verified identity, "
            "so no configuration scope can be evaluated for it."
        )
        raise PermissionError(REFUSAL)
    return claims


def caller_groups(claims: Mapping[str, Any]) -> List[str]:
    """The caller's Cognito groups, in whichever form the transport delivered them.

    A list, the REST API authorizer's comma-joined string, and the HTTP API JWT
    authorizer's bracketed ``"[Admin Reviewer]"`` string are all read, by the
    parser :mod:`idp_common.api_adapter` uses (:mod:`idp_common.cognito_groups`).
    """
    return groups_from_claim(claims.get("cognito:groups"))


def is_unscoped_caller(claims: Mapping[str, Any]) -> bool:
    return any(group in UNSCOPED_GROUPS for group in caller_groups(claims))


def resolve_caller_scope(
    claims: Mapping[str, Any],
    *,
    users_table_name: str,
    dynamodb: Any,
    cache: Optional[MutableMapping[str, Any]] = None,
    cache_ttl: float = SCOPE_CACHE_TTL_SECONDS,
) -> Optional[List[str]]:
    """The caller's scope, ``None`` for unrestricted, or a refusal.

    ``dynamodb`` may be a ``boto3.resource("dynamodb")`` or a zero-argument callable
    returning one; the callable form lets an Admin request return before any client
    is built.
    """
    if is_unscoped_caller(claims):
        return None
    resource = dynamodb() if callable(dynamodb) else dynamodb
    try:
        return resolve_allowed_config_versions(
            caller_email_from_claims(claims),
            caller_sub=caller_sub_from_claims(claims),
            users_table_name=users_table_name,
            dynamodb=resource,
            cache=cache,
            cache_ttl=cache_ttl,
        )
    except ScopeLookupError as exc:
        logger.warning(
            "Denied a document operation: the caller's allowedConfigVersions could "
            "not be resolved (%s)",
            exc,
        )
        raise PermissionError(REFUSAL) from exc


def tracked_config_version(tracking_table: Any, object_key: str) -> Any:
    """The profile on ``object_key``'s tracking row, ``None`` when it records none,
    or :data:`ABSENT` when there is no row."""
    response = tracking_table.get_item(
        Key={"PK": f"{DOCUMENT_PK_PREFIX}{object_key}", "SK": DOCUMENT_SK},
        ProjectionExpression="PK, " + ", ".join(CONFIG_VERSION_ATTRIBUTES),
    )
    return config_version_of_item(response.get("Item"))


def config_version_of_item(item: Optional[Mapping[str, Any]]) -> Any:
    """The profile recorded on a tracking row already in hand, in the same three-way
    form as :func:`tracked_config_version` — for a caller that has read the row for
    its own purposes and must not read it twice."""
    if not item:
        return ABSENT
    for attribute in CONFIG_VERSION_ATTRIBUTES:
        value = item.get(attribute)
        if value:
            return str(value)
    return None


def is_absent(value: Any) -> bool:
    return value is ABSENT


def assert_profile_in_scope(
    scope: Optional[Iterable[str]], profile: Optional[str], *, what: str = "document"
) -> None:
    """Refuse unless ``scope`` (``None`` = unrestricted) allows ``profile``."""
    if scope is None:
        return
    if not scope_allows(list(scope), profile):
        logger.warning(
            "Denied a %s operation: its configuration profile is outside the "
            "caller's allowedConfigVersions.",
            what,
        )
        raise ResourceAccessDenied(REFUSAL)


def refuse_if_scoped(scope: Optional[Iterable[str]], *, operation: str) -> None:
    """Refuse an operation that cannot honour a scope to any caller who has one.

    For reads that return rows across every profile with nothing to filter them
    on. ``None`` (unrestricted: an Admin, or an unscoped user in ``Off`` mode) is
    served; under strict isolation every non-admin has a scope, so such an
    operation becomes Admin-only.
    """
    if scope is None:
        return
    logger.warning(
        "Denied %s: the caller has a configuration scope, and this operation "
        "returns rows across every profile.",
        operation,
    )
    raise PermissionError(
        f"Unauthorized: {operation} is not available to a caller with a "
        f"configuration scope."
    )


def assert_document_in_scope(
    object_key: str,
    scope: Optional[Iterable[str]],
    *,
    tracking_table: Any = None,
    config_version_of: Optional[Callable[[str], Any]] = None,
) -> None:
    """Refuse unless ``scope`` allows the document tracked under ``object_key``.

    A no-op, with no read, for an unrestricted caller (``scope is None``).
    ``tracking_table`` may be a table or a zero-argument callable returning one, so
    a caller whose table name comes from the environment does not need it set for
    an unrestricted request. Otherwise the profile comes from
    ``config_version_of(key)`` when given (it must return
    :data:`ABSENT`, ``None`` or a name, as :func:`tracked_config_version` does)
    or from a ``GetItem`` on ``tracking_table``. A read failure propagates: the
    caller is a resolver whose error handling already turns it into a 5xx, which is
    a refusal, and swallowing it here could only ever be an allow.
    """
    if scope is None:
        return
    if config_version_of is None:
        if tracking_table is None:
            raise RuntimeError(
                "assert_document_in_scope needs a tracking table or a lookup for a "
                "scoped caller"
            )
        table = tracking_table() if callable(tracking_table) else tracking_table
        version = tracked_config_version(table, object_key)
    else:
        version = config_version_of(object_key)
    if is_absent(version):
        logger.warning(
            "Denied a document operation: no tracked document has that key, so its "
            "configuration profile cannot be determined."
        )
        raise ResourceAccessDenied(REFUSAL)
    assert_profile_in_scope(scope, version)


def require_document_scope(
    event: Optional[Mapping[str, Any]],
    object_keys: Iterable[str],
    *,
    users_table_name: str,
    dynamodb: Any,
    tracking_table: Any = None,
    config_version_of: Optional[Callable[[str], Any]] = None,
    cache: Optional[MutableMapping[str, Any]] = None,
    cache_ttl: float = SCOPE_CACHE_TTL_SECONDS,
) -> Optional[List[str]]:
    """Resolve the caller's scope and check every key against it, in one call.

    Returns the scope (``None`` for unrestricted) so a caller that also filters a
    listing can reuse it. Raises ``PermissionError`` on the first refused key; a
    batch with one out-of-scope key is refused whole, so it cannot be used to probe
    which keys are in scope one at a time.
    """
    claims = caller_claims(event)
    scope = resolve_caller_scope(
        claims,
        users_table_name=users_table_name,
        dynamodb=dynamodb,
        cache=cache,
        cache_ttl=cache_ttl,
    )
    if scope is None:
        return None
    if tracking_table is None and config_version_of is None:
        raise RuntimeError("require_document_scope needs a tracking table")
    for key in object_keys:
        assert_document_in_scope(
            key,
            scope,
            tracking_table=tracking_table,
            config_version_of=config_version_of,
        )
    return scope


#: The answer to a request that would make a Test Studio run's document an
#: evaluation baseline. ``copyToBaseline`` and ``saveDocumentSectionEdits`` (with a
#: baseline) refuse it with this text for every role: such a document's ground truth
#: is its test set's, edited in Test Studio.
TEST_RUN_BASELINE_REFUSAL = (
    "A Test Studio run's document cannot be used as an evaluation baseline; edit "
    "the test set's ground truth instead"
)


def _table_from(tracking_table: Any) -> Callable[[], Any]:
    """A zero-argument callable returning the table, from a table or such a callable.

    A table is recognised by what it does rather than by being callable, since a
    test double for one is callable too (the rule ``RunRecordLookup`` applies).
    """

    def table():
        if hasattr(tracking_table, "get_item"):
            return tracking_table
        return tracking_table()

    return table


def _marker_row(table: Callable[[], Any], object_key: str) -> Optional[Mapping]:
    """The tracking row of ``object_key`` projected to the Test Studio markers, or
    ``None`` when no document is tracked under it."""
    names = {
        f"#m{i}": name for i, name in enumerate(testrun_documents.MARKER_ATTRIBUTES)
    }
    return (
        table()
        .get_item(
            Key={"PK": f"{DOCUMENT_PK_PREFIX}{object_key}", "SK": DOCUMENT_SK},
            ProjectionExpression="PK, " + ", ".join(names),
            ExpressionAttributeNames=names,
        )
        .get("Item")
    )


def is_test_run_document_key(
    object_key: str,
    *,
    tracking_table: Any,
    item: Any = ABSENT,
    run_exists: Optional[Callable[[str], bool]] = None,
) -> bool:
    """Whether the document tracked under ``object_key`` was submitted by a test run.

    ``testrun_documents.is_test_run_document`` with the reads it needs: ``item`` is
    the document's tracking row when the caller has already read it (``None`` for no
    row); otherwise the row is read here, projected to the Test Studio markers.
    ``tracking_table`` may be a table or a zero-argument callable returning one, and
    is not built when a row in hand decides. ``run_exists`` is a shared
    ``RunRecordLookup`` for a caller judging many keys; one is made per call
    otherwise. An absent row is judged on the key alone.
    """
    table = _table_from(tracking_table)
    if item is ABSENT:
        item = _marker_row(table, object_key)
    return testrun_documents.is_test_run_document(
        object_key,
        item,
        run_exists
        if run_exists is not None
        else testrun_documents.RunRecordLookup(table),
    )


def hides_test_run_document(
    groups: Iterable[str],
    object_key: str,
    *,
    tracking_table: Any,
    item: Any = ABSENT,
    run_exists: Optional[Callable[[str], bool]] = None,
) -> bool:
    """Whether a caller in ``groups`` is withheld the document ``object_key``.

    True only for a caller holding none of ``testrun_documents.TEST_STUDIO_GROUPS``
    (a Viewer or a Reviewer) and a document a Test Studio run submitted
    (:func:`is_test_run_document_key`, whose arguments the rest are). A caller who
    holds one of those groups is answered at once, with no read.
    """
    if testrun_documents.may_read_test_run_documents(groups):
        return False
    return is_test_run_document_key(
        object_key, tracking_table=tracking_table, item=item, run_exists=run_exists
    )


def assert_not_hidden_test_run_document(
    claims: Mapping[str, Any],
    object_key: str,
    *,
    tracking_table: Any,
    item: Any = ABSENT,
    refuse_untracked: bool = True,
) -> None:
    """Refuse a document a Test Studio run submitted to a caller without Test Studio.

    :func:`refuse_withheld_document` for the caller whose verified ``claims`` these
    are; the rest of the arguments are its.
    """
    refuse_withheld_document(
        caller_groups(claims),
        object_key,
        tracking_table=tracking_table,
        item=item,
        refuse_untracked=refuse_untracked,
    )


def refuse_withheld_document(
    groups: Iterable[str],
    object_key: str,
    *,
    tracking_table: Any,
    item: Any = ABSENT,
    refuse_untracked: bool = True,
    run_exists: Optional[Callable[[str], bool]] = None,
) -> None:
    """Refuse a caller in ``groups`` a document they are not shown.

    A caller holding none of ``testrun_documents.TEST_STUDIO_GROUPS`` (a Viewer or
    a Reviewer) is not shown test-run documents, so every operation on one is
    refused with :data:`REFUSAL`, the message an out-of-scope document gets. The
    decision is :func:`hides_test_run_document`, whose arguments the rest are. A
    caller holding one of those groups is answered at once, with no read.

    **Such a caller is refused a key no document is tracked under too**, with the
    same message, so the answer to a key does not depend on whether it names a
    document, or a folder of a run, that exists. Without that, a missing key under
    a run's folder (refused, because the folder is a run's) and a missing key
    anywhere else (answered as missing) would tell the caller which runs exist —
    the rule :func:`assert_document_in_scope` already applies to a scoped caller.
    ``item`` is the key's tracking row when the caller has already read it, and
    ``None`` means there is none. ``refuse_untracked=False`` is for a caller that
    passes a key which need not be a tracked document (the knowledge-base answer's
    citation check), and keeps only the test-run rule.

    Each refusal is ``ResourceAccessDenied``: both decide about the key named.
    """
    groups = list(groups)
    if testrun_documents.may_read_test_run_documents(groups):
        return
    table = _table_from(tracking_table)
    if item is ABSENT:
        item = _marker_row(table, object_key)
    if item is None and refuse_untracked:
        logger.warning(
            "Denied a document operation: no tracked document has that key, and "
            "the caller has no Test Studio role, so its answer must not say whether "
            "the key exists."
        )
        raise ResourceAccessDenied(REFUSAL)
    if hides_test_run_document(
        groups, object_key, tracking_table=table, item=item, run_exists=run_exists
    ):
        logger.warning(
            "Denied a document operation: the document was submitted by a Test "
            "Studio run, and the caller has no Test Studio role."
        )
        raise ResourceAccessDenied(REFUSAL)


def assert_test_runs_in_scope(
    scope: Optional[Iterable[str]],
    test_run_ids: Iterable[str],
    *,
    tracking_table: Any,
) -> None:
    """Refuse unless every named test run's configuration profile is in ``scope``.

    A test run is scoped by the profile it ran under (``ConfigVersion`` on its
    ``testrun#<id>`` record), the same axis a document is: its documents are
    stamped with that profile. A run with no record, or with no profile recorded,
    is refused with the same message as an out-of-scope one, so the refusal does
    not say whether the id exists. The whole batch is refused on the first refused
    run, and every run is checked before the caller acts on any of them.

    A no-op, with no read, for an unrestricted caller (``scope is None``).
    ``tracking_table`` may be a table or a zero-argument callable returning one.
    """
    if scope is None:
        return
    # A table is recognised by what it does rather than by being callable, since a
    # test double for one is callable too (the rule RunRecordLookup applies).
    table = tracking_table if hasattr(tracking_table, "get_item") else tracking_table()
    for test_run_id in test_run_ids:
        item = table.get_item(
            Key=testrun_documents.run_record_key(str(test_run_id)),
            ProjectionExpression="PK, " + ", ".join(CONFIG_VERSION_ATTRIBUTES),
        ).get("Item")
        if not item:
            logger.warning(
                "Denied a test-run operation: no such run for a scoped caller"
            )
            raise ResourceAccessDenied(REFUSAL)
        assert_profile_in_scope(scope, config_version_of_item(item), what="test-run")


def authorize_document_read(
    event: Optional[Mapping[str, Any]],
    object_key: str,
    *,
    users_table_name: str,
    dynamodb: Any,
    tracking_table: Any,
    cache: Optional[MutableMapping[str, Any]] = None,
) -> None:
    """Refuse unless the caller of ``event`` may read the document ``object_key``.

    Both rules every read of one document applies, in one call:
    :func:`require_document_scope` (the configuration scope; a key no document is
    tracked under is refused to a scoped caller) and
    :func:`assert_not_hidden_test_run_document` (a Test Studio run's document, and
    an untracked key, are refused to a caller without Test Studio). Each refusal is
    :data:`REFUSAL`, so the answer does not say which rule refused, or whether the
    key exists. For an operation that does not return the document itself but acts
    on it with the service's own access, such as a chat turn that answers from its
    text, so that the operation refuses what ``getDocument`` refuses.
    """
    require_document_scope(
        event,
        [object_key],
        users_table_name=users_table_name,
        dynamodb=dynamodb,
        tracking_table=tracking_table,
        cache=cache,
    )
    assert_not_hidden_test_run_document(
        caller_claims(event), object_key, tracking_table=tracking_table
    )
