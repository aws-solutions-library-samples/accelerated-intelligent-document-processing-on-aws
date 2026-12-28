# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Server-side matching of per-user configuration-profile scope
(``allowedConfigVersions``).

A non-admin user may optionally be restricted to a set of Configuration Profiles.
That scope decides two things: which profiles they can read or edit, and which
*documents* they can see (a document is stamped with the profile it was processed
under). Both are security boundaries.

Lives in ``idp_common`` because the same rule is enforced in half a dozen
separate deploy artifacts — the configuration resolver, both document-list
resolvers, the reprocess resolver, the BDA sync resolver, and the document chat
processor. A scope check that drifts between them is a privilege-escalation bug,
which is exactly what happened before this module existed: the document-list
resolvers admitted any document whose ``ConfigVersion`` was absent, while the
configuration resolver denied an absent version.

Two rules, both deliberate:

- **An empty or unset scope means unrestricted.** This is the default for most
  users and must stay that way; scoping is opt-in per user. The one exception is a
  stack deployed with ``TenantIsolationMode=Strict``, where an unscoped non-admin
  resolves to a scope that matches nothing — see :func:`is_strict_isolation`.
- **A set scope fails closed.** A document or profile with no name to match
  against is denied, not admitted. An unnamed object cannot be proven in scope,
  and "cannot prove" must not mean "allow" on a security boundary.

Entries may be exact names (``lending``) or glob patterns (``lending-*``,
``uc?-prod``). Patterns exist because deployments predating revision history
encode lineage in the *name* (``usecaseA_v1``, ``usecaseA_v2``, …), so scoping a
user to a use case otherwise means re-granting on every iteration. Only an admin
can set a scope entry, and a profile created by anyone else must match one of the
creator's own pattern entries, so a pattern widens no one's access.

Matching is only half of the rule. The other half is *whose* scope is being
matched, and that is :func:`resolve_allowed_config_versions` — the fail-closed
UsersTable lookup every consumer must use rather than writing its own. It lives
here for the same reason ``scope_allows`` does: a lookup that drifts between call
sites is the same privilege-escalation bug as a matcher that drifts, and it had
already drifted into eight near-copies, each of which read an unresolvable caller
as an *unrestricted* one.

The caller is joined to their row on the **immutable Cognito ``sub``** where the
row records one, and on the ``email`` claim otherwise. See
:data:`USERS_TABLE_SUB_POINTER_PREFIX` for the two key spaces and why the sub one
needs no change to the table.
"""

from __future__ import annotations

import logging
import time
from fnmatch import fnmatchcase
from typing import Any, Iterable, List, Mapping, MutableMapping, Optional, Sequence

logger = logging.getLogger(__name__)

# Characters that make a scope entry a glob rather than a literal name.
_GLOB_CHARS = ("*", "?", "[")

# The UsersTable GSI the scope lookup reads, and the attribute it is keyed on.
# Named here so every consumer resolves the same index from one symbol: an index
# name is just a string, a wrong one raises only at runtime, and unit suites stub
# the DynamoDB layer — which is how a query against an index no template declared
# survived in the chat processor.
USERS_TABLE_SCOPE_INDEX = "EmailIndex"
USERS_TABLE_SCOPE_KEY = "email"

# The two key spaces that find a caller's scope row, and why they are not
# interchangeable.
#
# The row itself is ``PK``/``SK`` = ``USER#<userId>``, where ``userId`` is a
# ``uuid4`` minted by ``user_management`` and unrelated to any Cognito identifier.
# Nothing in a token names it, so a verified caller reaches it one of two ways:
#
# * **the immutable Cognito ``sub``**, via a *pointer item* in the same table whose
#   ``PK``/``SK`` is ``SUB#<sub>`` and which carries the ``userId``. This is the
#   durable join: a ``sub`` is assigned once per account and nothing a user or an
#   external IdP can change alters it.
# * **the ``email`` claim**, via :data:`USERS_TABLE_SCOPE_INDEX`. This is the
#   compatibility join, and it is the only one available for a row written before
#   the pointer existed or for a caller whose Cognito account this deployment's
#   user administration has never seen.
#
# Email alone is not a safe join, which is why the sub one exists. An address can
# stop matching the row it should find: a pool created with
# ``ExternalIdPEmailMutable=true`` lets a user change their own, Cognito re-applies
# an external IdP's ``AttributeMapping`` on every federated sign-in, and matching
# is case-sensitive while mail systems are not. Every one of those reads as "no
# row", and "no row" deliberately means *unrestricted* — so a divergence lifts the
# restriction silently. See ``docs/external-idp.md``.
#
# The pointer deliberately reuses the table's **existing** ``PK``/``SK`` key
# schema instead of adding a GSI. Nothing about the ``AWS::DynamoDB::Table``
# resource changes, so no deployment takes a table update for this: the read is a
# ``GetItem`` the IAM grants already allow (every scope consumer holds
# ``dynamodb:GetItem`` on the table as well as ``dynamodb:Query`` on its indexes),
# and there is no index-backfill window during which a fail-closed lookup would
# deny every scoped caller.
#
# ⚠️ A pointer item must NOT carry an ``email`` attribute. A DynamoDB GSI indexes
# only items that have its hash key, so an item without ``email`` is absent from
# :data:`USERS_TABLE_SCOPE_INDEX` entirely — which is what keeps pointers out of
# the email query's result page. Give a pointer an ``email`` and an email query
# could return the pointer in place of the row; the pointer carries no
# ``allowedConfigVersions``, so the scope would silently lift. This is asserted
# against a real index in the ``user_management`` writer suite.
USERS_TABLE_SUB_POINTER_PREFIX = "SUB#"
USERS_TABLE_USER_KEY_PREFIX = "USER#"
USERS_TABLE_SUB_ATTRIBUTE = "cognitoSub"

# The claim each lookup key is read from, and the only one for each. See
# caller_email_from_claims and caller_sub_from_claims.
SCOPE_KEY_CLAIM = "email"
SCOPE_SUB_CLAIM = "sub"

# How long a resolved scope may be reused within one Lambda container. Bursty UI
# polling otherwise costs one Query per request. Only *successful* lookups are
# cached; a failure is never remembered as an answer.
SCOPE_CACHE_TTL_SECONDS = 60.0


# Strict tenant isolation (the ``TenantIsolationMode`` stack parameter). Defined
# here rather than in ``idp_common.config.tenants`` because this file is vendored
# verbatim into resolvers that carry no ``idp_common``, and the strict half of the
# scope rule below has to work there too. ``tenants`` re-exports these.
TENANT_ISOLATION_ENV = "TENANT_ISOLATION_MODE"
ISOLATION_OFF = "Off"
ISOLATION_STRICT = "Strict"

# The scope an unscoped non-admin caller resolves to under strict isolation. An entry
# no profile can equal (profile names are validated to letters, digits, ``-``, ``_``
# and ``.``) and that is not a glob, so :func:`scope_allows` denies every profile and
# every document while a caller that only tests "is a scope set?" still reads the
# caller as restricted. A sentinel rather than a new return type, so that every one
# of this function's consumers inherits the rule without an edit.
STRICT_UNSCOPED_DENY = "\x00no-tenant-scope"


def is_strict_isolation(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether this function runs in a stack deployed with ``TenantIsolationMode=Strict``.

    Read per call rather than at import, so a test can set it. Anything other than
    the exact value ``Strict`` is off: the parameter is an enum, so a different
    value means the variable was not wired, and
    ``scripts/tests/test_tenant_isolation_wiring.py`` is what fails on that.
    """
    import os

    env = os.environ if environ is None else environ
    return env.get(TENANT_ISOLATION_ENV, ISOLATION_OFF) == ISOLATION_STRICT


# Where users' configuration scope comes from (the ``TenantGrantSource`` stack
# parameter): ``Manual`` (an Admin, in User Management), ``IdpClaim`` (the identity
# provider's claim at each fresh sign-in) or ``Api`` (an entitlement system). Under
# the last two an unscoped non-admin is denied exactly as under strict isolation,
# because the source of truth has not granted them a tenant -- and "no row yet" is
# the ordinary state of a user between their first sign-in and the first push.
TENANT_GRANT_SOURCE_ENV = "TENANT_GRANT_SOURCE"
GRANT_SOURCE_MANUAL = "Manual"
GRANT_SOURCE_IDP_CLAIM = "IdpClaim"
GRANT_SOURCE_API = "Api"
EXTERNAL_GRANT_SOURCES = (GRANT_SOURCE_IDP_CLAIM, GRANT_SOURCE_API)


def grants_are_external(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether an identity provider or entitlement system grants users' tenants."""
    import os

    env = os.environ if environ is None else environ
    return (
        env.get(TENANT_GRANT_SOURCE_ENV, GRANT_SOURCE_MANUAL) in EXTERNAL_GRANT_SOURCES
    )


def unscoped_is_denied(environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether an unscoped non-admin caller is denied rather than unrestricted.

    True under strict isolation, and whenever tenants are granted externally.
    """
    return is_strict_isolation(environ) or grants_are_external(environ)


class ScopeLookupError(Exception):
    """The caller's config-version scope could not be evaluated — deny.

    "Cannot evaluate" is not "unrestricted", and the difference is the whole
    point of this exception existing. A consumer that catches this MUST refuse
    the request: raise ``PermissionError`` (the REST dispatcher turns it into a
    403), or return the in-band ``{"success": false, "error": {"type":
    "Unauthorized"}}`` shape the configuration and sync resolvers use. Returning
    ``None`` instead silently disables RBAC for every scoped caller whenever the
    stack wiring, the IAM grant or the index name drifts — which is AUTH.T07.
    """


def caller_email_from_claims(claims: Optional[Mapping[str, Any]]) -> str:
    """The caller's email address, from the ``email`` claim and nothing else.

    This value is the hash key of a :data:`USERS_TABLE_SCOPE_INDEX` query, so it
    has to be an email address or it matches nothing.

    ⚠️ **There is deliberately no fallback to another field.** Every alternative
    identifier a claims set might carry — a ``cognito:username``, a username an
    adapter substituted for a missing email — is not an email address for every
    caller, and querying an email-keyed index with one matches no row. An empty
    page is indistinguishable from "this user has no restriction", so a fallback
    converts an *unresolvable* caller into an *unrestricted* one: silently, with
    no AWS fault required, and precisely for the callers whose claims are least
    like the ones the code was tested against. Returning the empty string instead
    lets :func:`resolve_allowed_config_versions` fall through to the ``sub`` join
    and, failing that, raise — and the request is denied.

    The Cognito ``sub`` is **not** a fallback for this value. It is a key into a
    different key space (see :data:`USERS_TABLE_SUB_POINTER_PREFIX`) and is read
    separately by :func:`caller_sub_from_claims`. Putting one where the other
    belongs is the substitution this docstring is about, not a second route.

    This is the same rule the Chat-with-Document processor states at its own
    ``_caller_email``; the two are deliberately identical because they are the
    same decision.

    Pass the value on unchanged, and never change its letter case: the
    :data:`USERS_TABLE_SCOPE_INDEX` query matches the stored address exactly, and
    user management stores it as typed, so a lowercased address misses the row of
    a user whose address has capitals and reads as unrestricted. Keep a lowercased
    form, where display or membership needs one, in a separate value (rule SCOPE7
    in ``scripts/tests/test_scope_lookup_fail_closed.py``).
    """
    if not isinstance(claims, Mapping):
        return ""
    return str(claims.get(SCOPE_KEY_CLAIM) or "").strip()


def caller_sub_from_claims(claims: Optional[Mapping[str, Any]]) -> str:
    """The caller's immutable Cognito ``sub``, from the ``sub`` claim and no other.

    Used only to build a :data:`USERS_TABLE_SUB_POINTER_PREFIX` key, never as the
    hash key of :data:`USERS_TABLE_SCOPE_INDEX` — the two key spaces are disjoint
    and each accepts exactly one identifier.

    ⚠️ **A request body is not a source for this value.** The ``sub`` must come
    from claims a transport verified. A body-supplied ``callerSub`` is chosen by
    the caller being restricted, so keying a scope on it is not a control; that
    is how the original instance of this defect class was written.
    """
    if not isinstance(claims, Mapping):
        return ""
    return str(claims.get(SCOPE_SUB_CLAIM) or "").strip()


def sub_pointer_key(caller_sub: str) -> dict:
    """The UsersTable key of the pointer item for one Cognito ``sub``.

    One function so the writer in ``user_management`` and every reader build the
    same key. A pointer that disagrees with its readers by one character is a
    silent "no row", which means unrestricted.
    """
    key = f"{USERS_TABLE_SUB_POINTER_PREFIX}{caller_sub}"
    return {"PK": key, "SK": key}


def user_row_key(user_id: str) -> dict:
    """The UsersTable key of the row holding one user's scope."""
    key = f"{USERS_TABLE_USER_KEY_PREFIX}{user_id}"
    return {"PK": key, "SK": key}


def normalize_scope(raw: Any) -> Optional[List[str]]:
    """
    Coerce a raw ``allowedConfigVersions`` attribute into a scope list.

    Returns None for "unrestricted" (absent, empty, or not a usable sequence) so
    callers can use a single ``if scope:`` test, and drops blank entries — a
    stray empty string must not become a rule that matches nothing.
    """
    if not raw:
        return None
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        logger.warning(
            f"Ignoring unusable allowedConfigVersions of type {type(raw).__name__}"
        )
        return None
    entries = [str(entry).strip() for entry in raw if str(entry).strip()]
    return entries or None


def is_pattern(entry: str) -> bool:
    """True when a scope entry is a glob rather than a literal profile name."""
    return any(char in entry for char in _GLOB_CHARS)


def scope_allows(scope: Optional[Sequence[str]], profile_name: Optional[str]) -> bool:
    """
    Whether a scope permits a Configuration Profile (or a document stamped with
    one).

    Args:
        scope: The caller's ``allowedConfigVersions``, or None/empty for
            unrestricted.
        profile_name: The profile name to test. An empty or missing name is
            **denied** whenever a scope is set — see the module docstring.
    """
    entries = normalize_scope(scope)
    if not entries:
        return True
    if not profile_name:
        return False
    name = str(profile_name)
    for entry in entries:
        if entry == name:
            return True
        if is_pattern(entry) and fnmatchcase(name, entry):
            return True
    return False


def filter_profiles(scope: Optional[Sequence[str]], names: Iterable[str]) -> List[str]:
    """Reduce an iterable of profile names to those the scope permits."""
    entries = normalize_scope(scope)
    if not entries:
        return list(names)
    return [name for name in names if scope_allows(entries, name)]


def _row_by_sub(table: Any, caller_sub: str) -> Optional[Mapping[str, Any]]:
    """The caller's row reached through the ``SUB#<sub>`` pointer, or None.

    Two ``GetItem`` calls rather than one: the pointer holds only the ``userId``,
    never a copy of the scope. A copy would be a second source of truth for an
    authorization decision, and ``update_user`` writes the scope to one place.

    A pointer that names a row which no longer exists returns None and logs — a
    user deleted without their pointer being cleaned up. The caller then tries the
    email join, exactly as it would for a caller with no pointer at all.

    ⚠️ **This leg cannot return an unrestricted row, and that is deliberate.** The
    writer's invariant is that a pointer exists only for a row carrying
    ``allowedConfigVersions`` (see ``_record_cognito_sub`` in ``user_management``),
    because this leg is read *first* and therefore decides the answer — a pointer at
    an unrestricted row would pin "unrestricted" ahead of whatever the email join
    would have found. A pointer that resolves an unscoped row means the invariant has
    been broken somewhere, so it is treated as stale rather than believed: the caller
    falls through to the email join, which can only tighten. The alternative —
    trusting it — is the one shape that would let this leg *widen* a scope.
    """
    pointer = table.get_item(Key=sub_pointer_key(caller_sub)).get("Item")
    if not pointer:
        return None
    user_id = str(pointer.get("userId") or "").strip()
    if not user_id:
        logger.warning(
            "A UsersTable %s pointer carries no userId; falling back to the %r join",
            USERS_TABLE_SUB_POINTER_PREFIX,
            SCOPE_KEY_CLAIM,
        )
        return None
    row = table.get_item(Key=user_row_key(user_id)).get("Item")
    if not row:
        logger.warning(
            "A UsersTable %s pointer names a row that does not exist; falling back "
            "to the %r join",
            USERS_TABLE_SUB_POINTER_PREFIX,
            SCOPE_KEY_CLAIM,
        )
        return None
    if not normalize_scope(row.get("allowedConfigVersions")):
        logger.warning(
            "A UsersTable %s pointer names a row carrying no allowedConfigVersions, "
            "which the writer's invariant forbids. Treating it as stale and falling "
            "back to the %r join; the pointer needs removing.",
            USERS_TABLE_SUB_POINTER_PREFIX,
            SCOPE_KEY_CLAIM,
        )
        return None
    return row


def _recorded_sub(row: Optional[Mapping[str, Any]]) -> str:
    """The Cognito ``sub`` a user row records, or the empty string."""
    return str((row or {}).get(USERS_TABLE_SUB_ATTRIBUTE) or "").strip()


def _row_by_email(
    table: Any, caller_email: str, key_factory: Any, caller_sub: str = ""
) -> Optional[Mapping[str, Any]]:
    """The caller's row reached through :data:`USERS_TABLE_SCOPE_INDEX`, or None.

    Cognito does not make ``email`` unique, and the grant writer gives each account
    sharing an address a row of its own, so an address can hold several rows. Every
    row for the address is read and one is chosen in the writer's order: the row
    recording ``caller_sub``, then a row recording no sub, then any other. A row
    recording another sub is returned rather than dropped so that
    :func:`resolve_allowed_config_versions` decides it — applied as a restriction
    where an unscoped caller is unrestricted, denied where one is not.
    """
    items: List[Mapping[str, Any]] = []
    kwargs: dict = {
        "IndexName": USERS_TABLE_SCOPE_INDEX,
        "KeyConditionExpression": key_factory(USERS_TABLE_SCOPE_KEY).eq(caller_email),
    }
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items") or [])
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    if not items:
        return None

    def rank(row: Mapping[str, Any]) -> int:
        recorded = _recorded_sub(row)
        if caller_sub and recorded == caller_sub:
            return 0
        return 1 if not recorded else 2

    return min(items, key=rank)


def find_scope_row(
    table: Any, caller_email: str, caller_sub: str = ""
) -> Optional[Mapping[str, Any]]:
    """The UsersTable row that holds one caller's scope, or None.

    The row lookup :func:`resolve_allowed_config_versions` performs, without its
    cache and without the judgement of the row it finds: the ``SUB#<sub>`` pointer
    first (:func:`_row_by_sub`), then every ``EmailIndex`` page for the address,
    choosing one row in the writer's order (:func:`_row_by_email`).

    Public so that a consumer applying its own mode rules to the row (the
    pii-anonymizer feature API, which reads the host's isolation mode from
    Parameter Store) still *finds* the same row as every host view. Read failures
    propagate; the caller turns them into a refusal.
    """
    from boto3.dynamodb.conditions import Key

    caller_sub = str(caller_sub or "").strip()
    row = _row_by_sub(table, caller_sub) if caller_sub else None
    if row is None and caller_email:
        row = _row_by_email(table, caller_email, Key, caller_sub)
    return row


def resolve_allowed_config_versions(
    caller_email: str,
    *,
    users_table_name: str,
    dynamodb: Any,
    caller_sub: str = "",
    cache: Optional[MutableMapping[str, Any]] = None,
    cache_ttl: float = SCOPE_CACHE_TTL_SECONDS,
) -> Optional[List[str]]:
    """Look up one caller's ``allowedConfigVersions``, failing CLOSED.

    The caller's row is looked for on the **immutable Cognito ``sub``** first and
    on the ``email`` claim second. The two are not a fallback chain over one key:
    each identifier is put only to the key space that indexes it (see
    :data:`USERS_TABLE_SUB_POINTER_PREFIX`), and neither is ever substituted for
    the other. The order is what makes the restriction survive an address that has
    diverged from the row it should match, for every row that records a ``sub``.

    Args:
        caller_email: The caller's email, as produced by
            :func:`caller_email_from_claims`. Nothing is substituted for an empty
            value and no email query is issued for one.
        users_table_name: ``USERS_TABLE_NAME``. Empty means the scope cannot be
            evaluated, which denies — the parent template wires this
            unconditionally for every consumer, so an empty value is a wiring
            regression, not a deployment without RBAC.
        dynamodb: The caller's ``boto3.resource("dynamodb")``. Passed in rather
            than built here so this module needs no boto3 at import time, which
            is what lets the two document-list resolvers vendor it verbatim
            without an ``idp_common`` layer.
        caller_sub: The caller's Cognito ``sub``, as produced by
            :func:`caller_sub_from_claims`. Optional, and empty on a transport
            that verifies no ``sub``; the email join then carries the lookup on
            its own, which is what every deployment did before pointers existed.
        cache: Optional per-container ``{key: {"scope": ..., "timestamp": ...}}``
            map, keyed on both identifiers. Only successful lookups are stored.
        cache_ttl: Seconds a cached scope stays usable.

    Returns:
        ``None`` when the caller is **unrestricted** — either no UsersTable row
        matches them, or the row sets no ``allowedConfigVersions``. This is the
        default for most users and is deliberate: scoping is opt-in per user, and
        denying on an empty page would lock every ordinary user out of the UI. It
        is the one "absence means allow" branch in this module, and it is an
        *answer* from the table, not a failure to get one.

        Under strict tenant isolation (:func:`is_strict_isolation`) that branch is
        closed: an unscoped caller gets ``[STRICT_UNSCOPED_DENY]``, which no profile
        matches. So does a caller whose ``sub`` differs from the one the matched row
        records, whenever an unscoped caller is denied (:func:`unscoped_is_denied`):
        that row's scope is another account's grant.

        Otherwise the list of profile names (or glob patterns) the caller may see,
        to be passed to :func:`scope_allows`.

    Raises:
        ScopeLookupError: whenever the scope cannot be *evaluated* — no table
            wired, neither identifier present on the verified identity, a failed
            DynamoDB read, or a caller who presents only a ``sub`` that no row
            records (there is then no second key to try, so the absence of a row
            is not an answer about this caller). Every consumer must turn this
            into a refusal; see the exception's docstring.
    """
    if not users_table_name:
        raise ScopeLookupError("USERS_TABLE_NAME is not configured")
    caller_sub = str(caller_sub or "").strip()
    if not caller_email and not caller_sub:
        raise ScopeLookupError(
            f"neither a {SCOPE_KEY_CLAIM!r} nor a {SCOPE_SUB_CLAIM!r} claim on the "
            "verified caller identity"
        )

    now = time.time()
    # Both identifiers are in the cache key. Keying on one alone would let a
    # caller resolved by sub serve a caller resolved by email, or the reverse.
    cache_key = f"{caller_sub}\x00{caller_email}"
    if cache is not None:
        cached = cache.get(cache_key)
        if cached and (now - cached["timestamp"]) < cache_ttl:
            return _resolve_for_mode(cached["scope"], cached.get("foreign", False))

    # boto3 is imported inside find_scope_row, not at module scope, so the matcher
    # above stays importable with no boto3 present and the vendored copies of this
    # file add no dependency to a bundle that does not already carry one.
    try:
        table = dynamodb.Table(users_table_name)
        row = find_scope_row(table, caller_email, caller_sub)
    except Exception as exc:  # noqa: BLE001
        # Deliberately no caller email, no sub and no table name in the message:
        # this lands in a log group, and the message is re-raised to a consumer
        # that may surface it. The index name is a constant, so it is safe and is
        # the one detail that distinguishes a missing IAM grant from a bad index.
        logger.error(
            "Config-version scope lookup failed (%s / %s), denying the request: %s",
            USERS_TABLE_SUB_POINTER_PREFIX,
            USERS_TABLE_SCOPE_INDEX,
            exc,
        )
        raise ScopeLookupError(
            f"UsersTable scope read failed ({USERS_TABLE_SCOPE_INDEX}): {exc}"
        ) from exc

    if row is None and not caller_email:
        # A sub-only caller whose sub no row records. Unlike an empty email page,
        # this is not an answer about the caller: their row may well exist and
        # simply predate the pointer writer, and there is no second key to try.
        # Reading it as "unrestricted" would be the fail-open this module exists
        # to prevent, so it denies.
        raise ScopeLookupError(
            f"no {SCOPE_KEY_CLAIM!r} claim, and no UsersTable row records this "
            f"caller's Cognito {SCOPE_SUB_CLAIM!r}"
        )

    # Whether the row records a *different* Cognito account than the caller.
    # Checked on whichever leg matched, not only the email one: on the pointer leg
    # it means the pointer and the row it names disagree about whose row it is.
    #
    # Cognito does not make ``email`` unique, so this is an address reassigned, an
    # account recreated under it, or a second live account with the same address
    # (a native and a federated one, say). What may be done with the row's scope
    # depends on the mode, so the raw scope and this flag are what is cached, and
    # :func:`_resolve_for_mode` decides per call.
    recorded_sub = _recorded_sub(row)
    foreign = bool(caller_sub and recorded_sub and recorded_sub != caller_sub)
    if foreign:
        logger.warning(
            "A UsersTable row found for the caller records a different Cognito %r "
            "than the caller presented; the row's %s needs reconciling.",
            SCOPE_SUB_CLAIM,
            USERS_TABLE_SUB_ATTRIBUTE,
        )

    scope = normalize_scope(row.get("allowedConfigVersions")) if row else None
    if cache is not None:
        cache[cache_key] = {"scope": scope, "foreign": foreign, "timestamp": now}
    return _resolve_for_mode(scope, foreign)


def _resolve_for_mode(scope: Optional[List[str]], foreign: bool) -> Optional[List[str]]:
    """The answer for a looked-up ``scope``, judged against the current mode.

    ``foreign`` is whether the row the scope came from records a different Cognito
    ``sub`` than the caller's. Where an unscoped caller is unrestricted (Manual
    grants, isolation Off) that row's scope is a restriction, and applying it can
    only tighten, so it is applied. Where an unscoped caller is denied (strict
    isolation, or tenants granted by an IdP claim or an entitlement push) it is the
    other account's tenant grant, which this caller has not been given, so the
    caller is denied.

    Applied after the cache, like :func:`_apply_isolation_mode`, so a cached answer
    is re-judged against the mode the function is running in.
    """
    if foreign and unscoped_is_denied():
        return [STRICT_UNSCOPED_DENY]
    return _apply_isolation_mode(scope)


def _apply_isolation_mode(scope: Optional[List[str]]) -> Optional[List[str]]:
    """``scope``, or the deny-all sentinel for an unscoped caller in strict mode,
    or when tenants are granted externally (:func:`unscoped_is_denied`).

    Applied after the cache, so a cached answer is re-judged against the mode the
    function is running in rather than the mode it was cached under.

    ⚠️ This function cannot tell an Admin from anyone else, so keeping Admins
    unrestricted in strict mode is each **consumer's** job: it must skip the lookup
    for an Admin, as the document-list resolvers do. A consumer that looks Admins up
    as well hands an unscoped Admin the deny sentinel in strict mode, so it has to
    recognise the sentinel: ``upload_resolver`` looks every caller up, holds an
    Admin who carries a scope row to it in both modes, and waives only the sentinel
    for an Admin. A consumer with its own lookup (the document chat processor) does
    not reach this rule at all and applies it by hand.
    """
    if scope is None and unscoped_is_denied():
        return [STRICT_UNSCOPED_DENY]
    return scope
