# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""MCP service credentials: client-credentials apps an Admin creates for the MCP server.

A service credential lets a non-human caller (a shared AWS Quick workflow, a nightly
integration, the MCP Connector) reach the MCP server with a role, a configuration
scope and, under tenant isolation, a tenant of its own, instead of the stack-wide
client every such caller used to share.

Each credential is its own Cognito app client, allowed the ``client_credentials``
flow only, with a one-hour access token. Its secret is written to Secrets Manager
(``<stack>/mcp/credentials/<clientId>``, encrypted with the stack's key) and shown
to the Admin once; nothing here returns it again. A row in the credentials table
records everything the gateway interceptor needs to resolve a token from it, and
the interceptor reads that row on every call, so a credential that is disabled,
revoked or expired is refused on the next request even while one of its tokens is
still valid. The client id is also added to (and on revocation removed from) the
gateway's JWT authorizer, through :mod:`idp_common.mcp_gateway`.

A gateway update can take minutes, which a caller answering inside API Gateway's
integration limit cannot wait for. So the gateway step can be left to finish
afterwards, with a marker on the row that the daily sweep also acts on:

* **revoke** with ``defer_cleanup=True`` writes only the authoritative row (refused
  from then on) and marks it ``cleanupPending``; :func:`finish_revocation` removes
  the gateway entry, the app client and the secret, and clears the marker.
* **create** and **rotate** given a ``gateway_deadline`` keep the credential when
  the deadline passes before the gateway has admitted the client, mark the row
  ``gatewayPending`` and return the secret as usual; :func:`finish_gateway_add`
  completes the addition. Until then the gateway refuses the client's tokens, so
  the credential starts working when the gateway's update finishes rather than
  at once. A no-overlap rotation keeps the old credential working until then (a
  day at most). Any other failure still withdraws the credential.

``CredentialServices.defer`` is how a caller asks for that finishing work to run
now (the credential manager Lambda invokes itself asynchronously); without it, or
when it fails, the sweep finishes it.

The rules a credential's role and scope must satisfy are the ones a user's must:

* the role is one of the stack's four roles; Admin only where an unscoped caller is
  unrestricted (``TenantIsolationMode=Off`` and ``TenantGrantSource=Manual``),
  because Admin is cross-tenant by design;
* where an unscoped caller is denied, every other credential needs a scope;
* a scope must sit inside one tenant, or inside no tenant
  (``idp_common.config.tenants.scope_rejection_reason``, which ``createUser`` uses);
* write tools only for roles that may write (Admin and Author).

Both the credential manager Lambda (the REST operations behind the MCP
Configuration page) and the SDK (``idp-cli mcp credentials``) call these functions,
so the two refuse exactly the same things.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from idp_common import mcp_gateway
from idp_common.config_scope import (
    STRICT_UNSCOPED_DENY,
    normalize_scope,
    unscoped_is_denied,
)

logger = logging.getLogger(__name__)

ROLES = ("Viewer", "Reviewer", "Author", "Admin")
WRITE_ROLES = ("Admin", "Author")
DEFAULT_EXPIRY_DAYS = 90
MAX_EXPIRY_DAYS = 3650
MAX_ROTATION_OVERLAP_DAYS = 7
EXPIRY_WARNING_DAYS = 14
ACCESS_TOKEN_MINUTES = 60
LAST_USED_RESOLUTION = timedelta(hours=1)
SECRET_RECOVERY_DAYS = 7
NAME_MAX = 64
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,63}$")

STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"
STATUS_REVOKED = "revoked"
STATUS_EXPIRED = "expired"


#: Seconds ``revoke_all`` keeps in hand for the custom resource to answer, and
#: ``sweep`` keeps in hand before starting another piece of unfinished work.
CLEANUP_RESERVE_SECONDS = 30

#: Row markers for work left to finish after the request that started it. Neither
#: is in :data:`PUBLIC_FIELDS`, so neither reaches an API response.
CLEANUP_PENDING = "cleanupPending"
GATEWAY_PENDING = "gatewayPending"
#: On a replacement made by a rotation with no overlap: the old credential's id,
#: revoked only once the gateway admits the replacement.
REVOKE_ON_ACTIVATION = "revokeOnActivation"

#: How long the old credential of a no-overlap rotation stays usable at most when
#: the replacement is not yet admitted at the gateway: the sweep's period, so the
#: sweep's expiry pass ends it even if the finishing task never runs.
PENDING_ROTATION_GRACE = timedelta(days=1)

#: The finishing tasks ``CredentialServices.defer`` is asked to run.
TASK_FINISH_REVOCATION = "finish-revocation"
TASK_FINISH_GATEWAY_ADD = "finish-gateway-add"
TASKS = (TASK_FINISH_REVOCATION, TASK_FINISH_GATEWAY_ADD)

#: AWS calls a create or rotate must still make after its gateway step whatever
#: the time: the rotation's write shortening the old credential, without which
#: the replacement would be withdrawn. Every other call after the gateway step is
#: bookkeeping that :class:`RequestBudget` lets skip.
MANDATORY_CALLS_AFTER_GATEWAY = 1


@dataclass
class RequestBudget:
    """The time a caller with a hard response deadline has, from ``started`` (a
    :func:`time.monotonic` value): ``limit_seconds`` in all, and
    ``call_worst_seconds`` for the longest one AWS call can take.

    Bookkeeping after the gateway step (a marker write, scheduling a finishing
    task, the no-overlap rotation's revocation of the old credential) runs only
    while :meth:`room` says that many more worst-case calls still fit, so it can
    never carry a response past ``limit_seconds``. Each of those is safe to skip,
    as the call sites say."""

    started: float
    limit_seconds: float
    call_worst_seconds: float
    #: Calls still to come that must run whatever the time, kept in hand by
    #: every :meth:`room` check made before them.
    reserved_calls: int = 0

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def room(self, calls: int = 1) -> bool:
        needed = (calls + self.reserved_calls) * self.call_worst_seconds
        return self.elapsed() + needed <= self.limit_seconds


class CredentialError(ValueError):
    """A request that must be refused, with a message the caller can act on."""


class CredentialNotFound(LookupError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def secret_name(stack_name: str, client_id: str) -> str:
    return f"{stack_name}/mcp/credentials/{client_id}"


@dataclass
class CredentialServices:
    """Everything the operations touch, injected so the SDK and the Lambda share
    one implementation and tests can supply moto clients."""

    cognito: Any
    secrets: Any
    table: Any
    control: Any
    gateway_id: str
    user_pool_id: str
    stack_name: str
    kms_key_id: str
    oauth_scopes: Sequence[str]
    token_url: str = ""
    gateway_url: str = ""
    tenants: Callable[[], List[Mapping[str, Any]]] = field(default=lambda: [])
    environ: Optional[Mapping[str, str]] = None
    notify: Optional[Callable[..., Any]] = None
    #: ``defer(task, client_id)`` schedules one of :data:`TASKS` to run soon, out
    #: of band. Failures are logged, never raised: the sweep is the backstop.
    defer: Optional[Callable[[str, str], Any]] = None
    #: Set by a caller that must answer by a deadline; see :class:`RequestBudget`.
    budget: Optional["RequestBudget"] = None


def _room(services: CredentialServices, what: str, calls: int = 1) -> bool:
    if services.budget is None or services.budget.room(calls):
        return True
    logger.warning(
        "Skipping %s: no time left in this request (%.1fs of %.1fs used)",
        what,
        services.budget.elapsed(),
        services.budget.limit_seconds,
    )
    return False


# --- validation -----------------------------------------------------------------


def validate_access(
    role: str,
    scope: Any,
    write_tools: bool,
    *,
    tenants: Sequence[Mapping[str, Any]],
    environ: Optional[Mapping[str, str]] = None,
    require_scope: bool = True,
) -> Optional[List[str]]:
    """The normalised scope, or :class:`CredentialError` naming what is wrong.

    ``require_scope=False`` is for ``TenantGrantSource=Api``, where a credential is
    created with no scope and receives one only from ``setMcpCredentialTenant``;
    until then it resolves to the scope no profile matches."""
    from idp_common.config.tenants import scope_rejection_reason

    if role not in ROLES:
        raise CredentialError(f"Role must be one of {', '.join(ROLES)}.")
    entries = normalize_scope(scope)
    if role == "Admin":
        if unscoped_is_denied(environ):
            raise CredentialError(
                "An Admin credential is cross-tenant, so it is available only when "
                "TenantIsolationMode is Off and TenantGrantSource is Manual."
            )
        if entries:
            raise CredentialError(
                "An Admin credential has no configuration scope, as an Admin user "
                "has none."
            )
        return None
    if write_tools and role not in WRITE_ROLES:
        raise CredentialError("Write tools are available only to Admin and Author.")
    if not entries and require_scope and unscoped_is_denied(environ):
        raise CredentialError(
            "This deployment runs with tenant isolation, so a credential needs a "
            "configuration scope inside one tenant."
        )
    if entries and STRICT_UNSCOPED_DENY in entries:
        raise CredentialError("That scope entry is reserved.")
    reason = scope_rejection_reason(entries, tenants) if entries else None
    if reason:
        raise CredentialError(reason)
    return entries


def _expiry(now: datetime, expires_in_days: Optional[int]) -> Optional[str]:
    if expires_in_days is None:
        expires_in_days = DEFAULT_EXPIRY_DAYS
    if expires_in_days == 0:
        return None
    if not isinstance(expires_in_days, int) or not (
        1 <= expires_in_days <= MAX_EXPIRY_DAYS
    ):
        raise CredentialError(
            f"Expiry must be 0 (never) or between 1 and {MAX_EXPIRY_DAYS} days."
        )
    return _iso(now + timedelta(days=expires_in_days))


def _validate_name(name: str) -> str:
    name = str(name or "").strip()
    if not _NAME_RE.match(name):
        raise CredentialError(
            f"Name must be 1 to {NAME_MAX} characters: letters, digits, spaces and "
            f". _ ( ) -"
        )
    return name


# --- the row --------------------------------------------------------------------

#: The fields a listing returns. Never the secret, which is not on the row.
PUBLIC_FIELDS = (
    "clientId",
    "name",
    "role",
    "allowedConfigVersions",
    "tenant",
    "writeTools",
    "enabled",
    "status",
    "createdBy",
    "createdAt",
    "updatedBy",
    "updatedAt",
    "expiresAt",
    "lastUsedAt",
    "rotatedFrom",
    "replacedBy",
    "secretArn",
    "kind",
)


def public(row: Mapping[str, Any]) -> Dict[str, Any]:
    out = {k: row.get(k) for k in PUBLIC_FIELDS if k in row}
    out["writeTools"] = bool(row.get("writeTools"))
    out["enabled"] = bool(row.get("enabled"))
    out["status"] = status_of(row)
    # A live credential the gateway does not admit yet: its tokens are refused at
    # the gateway until the deferred addition lands.
    out["activating"] = out["status"] != STATUS_REVOKED and bool(
        row.get(GATEWAY_PENDING)
    )
    if "allowedConfigVersions" in out:
        out["allowedConfigVersions"] = list(out["allowedConfigVersions"] or [])
    return out


def status_of(row: Mapping[str, Any], now: Optional[datetime] = None) -> str:
    if row.get("status") == STATUS_REVOKED:
        return STATUS_REVOKED
    expires = _parse(row.get("expiresAt"))
    if expires and expires <= (now or _now()):
        return STATUS_EXPIRED
    return STATUS_ACTIVE if row.get("enabled") else STATUS_DISABLED


def get_row(table: Any, client_id: str) -> Optional[Dict[str, Any]]:
    if not client_id:
        return None
    return table.get_item(Key={"clientId": client_id}, ConsistentRead=True).get("Item")


def _all_rows(table: Any) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    kwargs: Dict[str, Any] = {}
    while True:
        page = table.scan(**kwargs)
        rows.extend(page.get("Items") or [])
        key = page.get("LastEvaluatedKey")
        if not key:
            break
        kwargs["ExclusiveStartKey"] = key
    return rows


def list_credentials(services: CredentialServices) -> List[Dict[str, Any]]:
    return sorted(
        (public(r) for r in _all_rows(services.table)),
        key=lambda r: str(r.get("createdAt") or ""),
    )


def _audit(action: str, actor: str, row: Mapping[str, Any], **extra: Any) -> None:
    """One structured line per change: the acting principal, the credential's id
    and name and the new access. Never the secret."""
    entry = {
        "audit": "mcp-credential",
        "action": action,
        "actor": actor,
        "clientId": row.get("clientId"),
        "name": row.get("name"),
        "role": row.get("role"),
        "allowedConfigVersions": list(row.get("allowedConfigVersions") or []),
        "writeTools": bool(row.get("writeTools")),
        "enabled": bool(row.get("enabled")),
    }
    entry.update(extra)
    logger.info(json.dumps(entry, default=str))


# --- operations -------------------------------------------------------------------


def _new_client(services: CredentialServices, name: str) -> Dict[str, Any]:
    client = services.cognito.create_user_pool_client(
        UserPoolId=services.user_pool_id,
        ClientName=f"mcp-{re.sub(r'[^A-Za-z0-9-]+', '-', name)[:100]}",
        GenerateSecret=True,
        AllowedOAuthFlows=["client_credentials"],
        AllowedOAuthFlowsUserPoolClient=True,
        AllowedOAuthScopes=list(services.oauth_scopes),
        SupportedIdentityProviders=["COGNITO"],
        AccessTokenValidity=ACCESS_TOKEN_MINUTES,
        TokenValidityUnits={"AccessToken": "minutes"},
        # No user sign-in flow and no attribute a user could write through this
        # client: left unset, Cognito allows SRP and custom-auth sign-in and lets
        # a user's token write every mutable attribute. email is listed because
        # the pool requires it, and a required attribute must be writable.
        ExplicitAuthFlows=["ALLOW_REFRESH_TOKEN_AUTH"],
        ReadAttributes=["email"],
        WriteAttributes=["email"],
        EnableTokenRevocation=True,
        PreventUserExistenceErrors="ENABLED",
    )["UserPoolClient"]
    return client


def _store_secret(services: CredentialServices, name: str, client: Mapping[str, Any]):
    return services.secrets.create_secret(
        Name=secret_name(services.stack_name, client["ClientId"]),
        Description=f"MCP service credential {name}",
        KmsKeyId=services.kms_key_id,
        SecretString=json.dumps(
            {
                "clientId": client["ClientId"],
                "clientSecret": client["ClientSecret"],
                "tokenUrl": services.token_url,
            }
        ),
        Tags=[
            {"Key": "idp:stack-name", "Value": services.stack_name},
            {"Key": "idp:mcp-credential", "Value": name},
        ],
    )["ARN"]


def _discard(services: CredentialServices, client_id: str) -> None:
    """Best-effort removal of a half-created credential's client and secret."""
    for call in (
        lambda: services.cognito.delete_user_pool_client(
            UserPoolId=services.user_pool_id, ClientId=client_id
        ),
        lambda: services.secrets.delete_secret(
            SecretId=secret_name(services.stack_name, client_id),
            ForceDeleteWithoutRecovery=True,
        ),
    ):
        try:
            call()
        except Exception as exc:  # noqa: BLE001 - cleanup after a failure
            logger.warning("Cleanup after a failed credential create: %s", exc)


def _defer(services: CredentialServices, task: str, client_id: str) -> bool:
    """Ask for ``task`` to run out of band. ``False`` when nothing was scheduled,
    which leaves the row's marker for the sweep."""
    if services.defer is None:
        return False
    if not _room(services, f"scheduling {task} for {client_id}"):
        return False
    try:
        services.defer(task, client_id)
    except Exception as exc:  # noqa: BLE001 - the sweep finishes it instead
        logger.warning(
            "Could not schedule %s for MCP credential %s; the daily sweep will "
            "finish it: %s",
            task,
            client_id,
            exc,
        )
        return False
    return True


def _mark(
    services: CredentialServices,
    client_id: str,
    *,
    set_values: Optional[Mapping[str, Any]] = None,
    remove: Sequence[str] = (),
    only_if_not_revoked: bool = False,
) -> bool:
    """Set or clear bookkeeping attributes on a row that exists. ``False`` when the
    write was refused, failed or did not fit the request's budget; never raises,
    because the marker is bookkeeping and the authoritative state is already
    written."""
    if not _room(services, f"a marker write on {client_id}"):
        return False
    names: Dict[str, str] = {}
    values: Dict[str, Any] = {}
    sets, removes = [], []
    for i, (key, value) in enumerate((set_values or {}).items()):
        names[f"#s{i}"] = key
        values[f":s{i}"] = value
        sets.append(f"#s{i} = :s{i}")
    for i, key in enumerate(remove):
        names[f"#r{i}"] = key
        removes.append(f"#r{i}")
    expression = ""
    if sets:
        expression += "SET " + ", ".join(sets)
    if removes:
        expression += " REMOVE " + ", ".join(removes)
    condition = "attribute_exists(clientId)"
    if only_if_not_revoked:
        condition = _NOT_REVOKED
        names["#rv"] = "status"
        values[":rv"] = STATUS_REVOKED
    kwargs: Dict[str, Any] = dict(
        Key={"clientId": client_id},
        UpdateExpression=expression.strip(),
        ExpressionAttributeNames=names,
        ConditionExpression=condition,
    )
    if values:
        kwargs["ExpressionAttributeValues"] = values
    try:
        services.table.update_item(**kwargs)
    except Exception as exc:  # noqa: BLE001 - bookkeeping only
        logger.warning("Could not update MCP credential %s markers: %s", client_id, exc)
        return False
    return True


def _issue(
    services: CredentialServices,
    *,
    name: str,
    role: str,
    scope: Optional[List[str]],
    tenant: Optional[str],
    write_tools: bool,
    expires_at: Optional[str],
    actor: str,
    now: datetime,
    extra: Optional[Mapping[str, Any]] = None,
    gateway_deadline: Optional[float] = None,
    schedule_finish: bool = True,
) -> tuple:
    """``(result, gateway_pending)``. Make the app client, the secret and the row,
    then admit the client at the gateway. A failure anywhere withdraws all of it, except one: the gateway not
    finishing before ``gateway_deadline``. That is not a refusal (the update may
    still land), and withdrawing then would lose a secret the caller is about to
    be shown, so the credential is kept, marked ``gatewayPending`` and the
    addition is deferred (scheduled here unless ``schedule_finish`` is false, for
    a caller that has more to record on the row first)."""
    client = _new_client(services, name)
    client_id = client["ClientId"]
    gateway_pending: Optional[str] = None
    try:
        secret_arn = _store_secret(services, name, client)
        row: Dict[str, Any] = {
            "clientId": client_id,
            "name": name,
            "role": role,
            "writeTools": bool(write_tools),
            "enabled": True,
            "status": STATUS_ACTIVE,
            "kind": "admin",
            "createdBy": actor,
            "createdAt": _iso(now),
            "secretArn": secret_arn,
        }
        if scope:
            row["allowedConfigVersions"] = list(scope)
        if tenant:
            row["tenant"] = tenant
        if expires_at:
            row["expiresAt"] = expires_at
        row.update(extra or {})
        services.table.put_item(
            Item=row, ConditionExpression="attribute_not_exists(clientId)"
        )
        try:
            mcp_gateway.update_allowed_clients(
                services.control,
                services.gateway_id,
                add=[client_id],
                deadline=gateway_deadline,
            )
        except mcp_gateway.GatewayDeadlineExceeded as exc:
            gateway_pending = str(exc)
    except Exception:
        try:
            services.table.delete_item(Key={"clientId": client_id})
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cleanup of a failed credential row: %s", exc)
        _discard(services, client_id)
        raise
    if gateway_pending is not None:
        logger.warning(
            "MCP credential %s was created but the gateway had not admitted it "
            "before the deadline; finishing that out of band: %s",
            client_id,
            gateway_pending,
        )
        row[GATEWAY_PENDING] = True
        # Both of these may be skipped for want of time (see RequestBudget). That
        # is safe: finish_gateway_add needs no marker, and the daily sweep's
        # _reconcile_gateway adds every credential that is not revoked to the
        # gateway whether or not its row is marked.
        _mark(
            services,
            client_id,
            set_values={GATEWAY_PENDING: True, "gatewayError": gateway_pending},
            only_if_not_revoked=True,
        )
        if schedule_finish:
            _defer(services, TASK_FINISH_GATEWAY_ADD, client_id)
    result = {
        "credential": public(row),
        "clientId": client_id,
        "clientSecret": client["ClientSecret"],
        "tokenUrl": services.token_url,
        "gatewayUrl": services.gateway_url,
        "secretArn": secret_arn,
        "oauthScopes": list(services.oauth_scopes),
    }
    return result, gateway_pending is not None


def create_credential(
    services: CredentialServices,
    *,
    name: str,
    role: str,
    allowed_config_versions: Any = None,
    write_tools: bool = False,
    expires_in_days: Optional[int] = None,
    actor: str,
    now: Optional[datetime] = None,
    gateway_deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Create a credential; the only response that ever carries its secret.

    ``gateway_deadline`` (a :func:`time.monotonic` value) bounds the wait for the
    gateway to admit the new client; see :func:`_issue` for what happens when it
    passes."""
    now = now or _now()
    name = _validate_name(name)
    api = _source_is_api(services.environ)
    if api and normalize_scope(allowed_config_versions):
        raise CredentialError(
            "Tenants are granted by the entitlement system here; create the "
            "credential without a scope and use setMcpCredentialTenant."
        )
    scope = validate_access(
        role,
        allowed_config_versions,
        write_tools,
        tenants=services.tenants(),
        environ=services.environ,
        require_scope=not api,
    )
    result, _pending = _issue(
        services,
        name=name,
        role=role,
        scope=scope,
        tenant=None,
        write_tools=write_tools,
        expires_at=_expiry(now, expires_in_days),
        actor=actor,
        now=now,
        gateway_deadline=gateway_deadline,
    )
    _audit("create", actor, result["credential"])
    return result


#: Every change but revocation itself is conditional on the row not being revoked
#: at the moment of the write, so a change that read the row before a concurrent
#: revoke cannot write it back to active.
_NOT_REVOKED = "attribute_exists(clientId) AND #rv <> :rv"


def _guarded(
    services: CredentialServices, client_id: str, write: Dict[str, Any]
) -> Dict[str, Any]:
    try:
        return services.table.update_item(**write)["Attributes"]
    except services.table.meta.client.exceptions.ConditionalCheckFailedException as exc:
        raise CredentialError(
            f"Credential {client_id} was revoked, or removed, while it was being "
            "changed."
        ) from exc


def _require(services: CredentialServices, client_id: str) -> Dict[str, Any]:
    row = get_row(services.table, client_id)
    if not row:
        raise CredentialNotFound(f"No MCP credential {client_id!r}.")
    return row


def update_credential(
    services: CredentialServices,
    client_id: str,
    *,
    role: Optional[str] = None,
    allowed_config_versions: Any = None,
    write_tools: Optional[bool] = None,
    enabled: Optional[bool] = None,
    clear_scope: bool = False,
    actor: str,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Change a credential's role, scope, write tools or enabled flag. Never its
    secret. A revoked credential cannot be changed."""
    now = now or _now()
    row = _require(services, client_id)
    if row.get("status") == STATUS_REVOKED:
        raise CredentialError("A revoked credential cannot be changed.")
    new_role = role if role is not None else row.get("role")
    if clear_scope:
        scope_in: Any = None
    elif allowed_config_versions is not None:
        scope_in = allowed_config_versions
    else:
        scope_in = row.get("allowedConfigVersions")
    new_write = bool(row.get("writeTools")) if write_tools is None else write_tools
    api = _source_is_api(services.environ)
    if api and (clear_scope or allowed_config_versions is not None):
        raise CredentialError(
            "Tenants are granted by the entitlement system here; use "
            "setMcpCredentialTenant."
        )
    scope = validate_access(
        str(new_role),
        scope_in,
        new_write,
        tenants=services.tenants(),
        environ=services.environ,
        require_scope=not api,
    )
    names = {"#u": "updatedAt", "#b": "updatedBy", "#r": "role", "#w": "writeTools"}
    values: Dict[str, Any] = {
        ":u": _iso(now),
        ":b": actor,
        ":r": new_role,
        ":w": new_write,
    }
    sets = ["#u = :u", "#b = :b", "#r = :r", "#w = :w"]
    removes: List[str] = []
    names["#s"] = "allowedConfigVersions"
    if scope:
        sets.append("#s = :s")
        values[":s"] = list(scope)
    else:
        removes.append("#s")
    if enabled is not None:
        names["#e"] = "enabled"
        names["#st"] = "status"
        sets += ["#e = :e", "#st = :st"]
        values[":e"] = bool(enabled)
        values[":st"] = STATUS_ACTIVE if enabled else STATUS_DISABLED
    expression = "SET " + ", ".join(sets)
    if removes:
        expression += " REMOVE " + ", ".join(removes)
    write = dict(
        Key={"clientId": client_id},
        UpdateExpression=expression,
        ExpressionAttributeNames={**names, "#rv": "status"},
        ExpressionAttributeValues={**values, ":rv": STATUS_REVOKED},
        ConditionExpression=_NOT_REVOKED,
        ReturnValues="ALL_NEW",
    )
    updated = _guarded(services, client_id, write)
    _audit("update", actor, updated)
    return public(updated)


def _source_is_api(environ: Optional[Mapping[str, str]]) -> bool:
    import os

    from idp_common.config_scope import GRANT_SOURCE_API, TENANT_GRANT_SOURCE_ENV

    env = os.environ if environ is None else environ
    return env.get(TENANT_GRANT_SOURCE_ENV) == GRANT_SOURCE_API


def set_credential_tenant(
    services: CredentialServices,
    client_id: str,
    tenant_id: Optional[str],
    *,
    actor: str,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Grant a credential one tenant, or none, as ``setUserTenant`` does for a user:
    the scope becomes exactly the tenant's profile pattern, or the marker no profile
    matches. Only where ``TenantGrantSource`` is ``Api``."""
    from idp_common.user_scope import scope_for_resolution

    now = now or _now()
    if not _source_is_api(services.environ):
        raise CredentialError(
            "setMcpCredentialTenant is available only when TenantGrantSource is Api."
        )
    row = _require(services, client_id)
    if row.get("role") == "Admin":
        raise CredentialError("An Admin credential is cross-tenant by design.")
    if row.get("status") == STATUS_REVOKED:
        raise CredentialError("A revoked credential cannot be changed.")
    tenant = None
    if tenant_id:
        tenant = next(
            (t for t in services.tenants() if t.get("tenantId") == tenant_id), None
        )
        if tenant is None:
            raise CredentialError(f"Tenant {tenant_id!r} is not declared.")
    scope = scope_for_resolution({"tenant": tenant})
    updated = _guarded(
        services,
        client_id,
        dict(
            Key={"clientId": client_id},
            UpdateExpression=(
                "SET allowedConfigVersions = :s, tenant = :t, updatedAt = :u, "
                "updatedBy = :b"
            ),
            ExpressionAttributeNames={"#rv": "status"},
            ExpressionAttributeValues={
                ":s": scope,
                ":t": tenant_id or "",
                ":u": _iso(now),
                ":b": actor,
                ":rv": STATUS_REVOKED,
            },
            ConditionExpression=_NOT_REVOKED,
            ReturnValues="ALL_NEW",
        ),
    )
    _audit("set-tenant", actor, updated, tenant=tenant_id)
    return public(updated)


def rotate_credential(
    services: CredentialServices,
    client_id: str,
    *,
    overlap_days: int = MAX_ROTATION_OVERLAP_DAYS,
    actor: str,
    now: Optional[datetime] = None,
    gateway_deadline: Optional[float] = None,
    defer_cleanup: bool = False,
) -> Dict[str, Any]:
    """Issue a replacement with the same role, scope and write tools, and shorten
    the old credential's life to ``overlap_days`` (at most seven) so callers can
    move across. The replacement's secret is shown once, as on create.

    ``gateway_deadline`` is as for :func:`create_credential`, and
    ``defer_cleanup`` as for :func:`revoke_credential`, applied to the revocations
    a rotation makes."""
    now = now or _now()
    if not isinstance(overlap_days, int) or not (
        0 <= overlap_days <= MAX_ROTATION_OVERLAP_DAYS
    ):
        raise CredentialError(
            f"The overlap must be between 0 and {MAX_ROTATION_OVERLAP_DAYS} days."
        )
    old = _require(services, client_id)
    if status_of(old, now) != STATUS_ACTIVE:
        raise CredentialError("Only an active credential can be rotated.")
    scope = validate_access(
        str(old.get("role")),
        old.get("allowedConfigVersions"),
        bool(old.get("writeTools")),
        tenants=services.tenants(),
        environ=services.environ,
        require_scope=not _source_is_api(services.environ),
    )
    old_expiry = _parse(old.get("expiresAt"))
    old_created = _parse(old.get("createdAt"))
    lifetime = (
        (old_expiry - old_created).days
        if old_expiry and old_created
        else DEFAULT_EXPIRY_DAYS
    )
    # The shortening write below must run, so the bookkeeping inside _issue keeps
    # time in hand for it.
    if services.budget is not None:
        services.budget.reserved_calls = MANDATORY_CALLS_AFTER_GATEWAY
    result, pending = _issue(
        services,
        name=str(old.get("name")),
        role=str(old.get("role")),
        scope=scope,
        tenant=old.get("tenant") or None,
        write_tools=bool(old.get("writeTools")),
        expires_at=_iso(now + timedelta(days=max(1, lifetime))) if old_expiry else None,
        actor=actor,
        now=now,
        extra={"rotatedFrom": client_id},
        gateway_deadline=gateway_deadline,
        schedule_finish=False,
    )
    new_id = result["clientId"]
    # With no overlap and a replacement the gateway does not admit yet, ending the
    # old credential now would leave its callers with nothing that works. It is
    # revoked when the replacement is admitted instead, and expires within
    # PENDING_ROTATION_GRACE if that never happens.
    hold_old = overlap_days == 0 and pending
    cutover = now + (
        PENDING_ROTATION_GRACE if hold_old else timedelta(days=overlap_days)
    )
    if old_expiry and old_expiry < cutover:
        cutover = old_expiry
    if services.budget is not None:
        services.budget.reserved_calls = 0
    try:
        _guarded(
            services,
            client_id,
            dict(
                Key={"clientId": client_id},
                UpdateExpression="SET expiresAt = :x, replacedBy = :n, "
                "updatedAt = :u, updatedBy = :b",
                ExpressionAttributeNames={"#rv": "status"},
                ExpressionAttributeValues={
                    ":x": _iso(cutover),
                    ":n": result["clientId"],
                    ":u": _iso(now),
                    ":b": actor,
                    ":rv": STATUS_REVOKED,
                },
                ConditionExpression=_NOT_REVOKED,
                ReturnValues="ALL_NEW",
            ),
        )
    except Exception:
        # The replacement's secret has not been shown to anyone, so a replacement
        # whose old credential cannot be shortened is withdrawn rather than left
        # working beside it.
        revoke_credential(
            services,
            result["clientId"],
            actor=actor,
            now=now,
            reason="rotate-failed",
            defer_cleanup=defer_cleanup,
        )
        raise
    _audit("rotate", actor, result["credential"], replaces=client_id)
    if hold_old:
        _mark(
            services,
            new_id,
            set_values={REVOKE_ON_ACTIVATION: client_id},
            only_if_not_revoked=True,
        )
    if pending:
        _defer(services, TASK_FINISH_GATEWAY_ADD, new_id)
    # The two bookkeeping steps above may be skipped for want of time. Without
    # REVOKE_ON_ACTIVATION nothing revokes the old credential when the replacement
    # is admitted, so it stays active, as is safe, until the expiry the shortening
    # write gave it (PENDING_ROTATION_GRACE). The revocation below may be skipped
    # too (it is three calls): the shortening write already set the old
    # credential's expiry to now, so it is refused as expired, and the sweep
    # revokes it.
    if (
        overlap_days == 0
        and not hold_old
        and _room(services, f"revoking replaced {client_id}", calls=3)
    ):
        revoke_credential(
            services, client_id, actor=actor, now=now, defer_cleanup=defer_cleanup
        )
    return result


def revoke_credential(
    services: CredentialServices,
    client_id: str,
    *,
    actor: str,
    now: Optional[datetime] = None,
    reason: str = STATUS_REVOKED,
    defer_cleanup: bool = False,
) -> Dict[str, Any]:
    """Refuse the credential at once, then remove its client, its secret (with a
    seven-day recovery window) and its gateway entry. The row stays, marked
    revoked, so the listing still shows who created and revoked it.

    The row is changed first: from that write on, the interceptor refuses every
    token from the client, so the later steps can fail without leaving a
    credential that still works. The same write marks the row ``cleanupPending``,
    which :func:`finish_revocation` clears once every later step is done.

    ``defer_cleanup=True`` stops after that write and asks ``services.defer`` to
    run :func:`finish_revocation`, for a caller that must answer before a gateway
    update could finish; the sweep finishes whatever that does not."""
    now = now or _now()
    _require(services, client_id)
    updated = _write_revoked(services, client_id, actor=actor, now=now)
    if defer_cleanup:
        scheduled = _defer(services, TASK_FINISH_REVOCATION, client_id)
        _audit(
            "revoke",
            actor,
            updated,
            reason=reason,
            cleanup="deferred" if scheduled else "left-for-sweep",
        )
        return public(updated)
    errors = finish_revocation(services, client_id, audit=False).get("errors", [])
    _audit("revoke", actor, updated, reason=reason, cleanup_errors=errors)
    return public(updated)


def _write_revoked(
    services: CredentialServices, client_id: str, *, actor: str, now: datetime
) -> Dict[str, Any]:
    """The authoritative write of a revocation: refused from here on, and marked
    for :func:`finish_revocation`."""
    return services.table.update_item(
        Key={"clientId": client_id},
        UpdateExpression="SET enabled = :f, #st = :r, revokedAt = :u, revokedBy = :b,"
        " updatedAt = :u, updatedBy = :b, #cp = :t REMOVE #gp",
        ExpressionAttributeNames={
            "#st": "status",
            "#cp": CLEANUP_PENDING,
            "#gp": GATEWAY_PENDING,
        },
        ExpressionAttributeValues={
            ":f": False,
            ":r": STATUS_REVOKED,
            ":u": _iso(now),
            ":b": actor,
            ":t": True,
        },
        ReturnValues="ALL_NEW",
    )["Attributes"]


def _already_gone(exc: Exception) -> bool:
    """A delete that found nothing to delete: the step is done."""
    return "ResourceNotFound" in type(exc).__name__ + str(exc)


def _secret_scheduled_for_deletion(services: CredentialServices, client_id: str):
    """Whether the secret is already scheduled for deletion, which a second
    ``DeleteSecret`` refuses rather than accepting as done."""
    try:
        described = services.secrets.describe_secret(
            SecretId=secret_name(services.stack_name, client_id)
        )
    except Exception:  # noqa: BLE001 - unknown counts as not done
        return False
    return bool(described.get("DeletedDate"))


def finish_revocation(
    services: CredentialServices,
    client_id: str,
    *,
    deadline: Optional[float] = None,
    audit: bool = True,
) -> Dict[str, Any]:
    """The steps of a revocation after the row: take the client off the gateway,
    delete its app client and its secret (both kept for a ``stack-default``
    credential, whose client the stack owns).

    Idempotent, and safe to run for any client id: it acts only on a row that is
    already revoked, so it can never take away a working credential. A step that
    finds its object gone counts as done. ``cleanupPending`` is cleared only when
    every step is done; otherwise ``cleanupError`` records why, and the marker
    stays for the sweep. ``deadline`` bounds the gateway wait as in
    :func:`idp_common.mcp_gateway.update_allowed_clients`."""
    row = get_row(services.table, client_id)
    if not row:
        return {"clientId": client_id, "complete": False, "skipped": "not found"}
    if row.get("status") != STATUS_REVOKED:
        logger.warning(
            "Rejecting revocation cleanup for MCP credential %s: it is not revoked",
            client_id,
        )
        return {"clientId": client_id, "complete": False, "skipped": "not revoked"}
    errors: List[str] = []
    try:
        mcp_gateway.update_allowed_clients(
            services.control, services.gateway_id, remove=[client_id], deadline=deadline
        )
    except Exception as exc:  # noqa: BLE001 - the row already refuses the client
        errors.append(f"gateway: {exc}")
    if row.get("kind") != KIND_STACK_DEFAULT:
        for what, call in (
            (
                "client",
                lambda: services.cognito.delete_user_pool_client(
                    UserPoolId=services.user_pool_id, ClientId=client_id
                ),
            ),
            (
                "secret",
                lambda: services.secrets.delete_secret(
                    SecretId=secret_name(services.stack_name, client_id),
                    RecoveryWindowInDays=SECRET_RECOVERY_DAYS,
                ),
            ),
        ):
            try:
                call()
            except Exception as exc:  # noqa: BLE001
                if _already_gone(exc):
                    continue
                if what == "secret" and _secret_scheduled_for_deletion(
                    services, client_id
                ):
                    continue
                errors.append(f"{what}: {exc}")
    if errors:
        _mark(services, client_id, set_values={"cleanupError": "; ".join(errors)})
    else:
        _mark(services, client_id, remove=(CLEANUP_PENDING, "cleanupError"))
    if audit:
        _audit("revoke-cleanup", "mcp-credential-manager", row, cleanup_errors=errors)
    return {"clientId": client_id, "complete": not errors, "errors": errors}


def finish_gateway_add(
    services: CredentialServices,
    client_id: str,
    *,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Admit a created credential's client at the gateway, after a create or
    rotate whose gateway step did not finish in time.

    Never re-admits a revoked client. The row is read before the addition and
    again after it has landed. A revoke whose row write came before the second
    read is seen there, and the client is taken off again here, because that
    revoke's own removal may have run before this addition landed. A revoke whose
    row write came after it runs its removal after this addition landed, so its
    removal wins. Either way the interceptor refuses the revoked client from its
    row write on. Safe to run for any client id: it only ever admits a registry
    credential that is not revoked, which the sweep's reconciliation does too.

    Once admitted, a replacement from a no-overlap rotation revokes the
    credential it replaced (``revokeOnActivation``), and only that one: the old
    row must name this one as ``replacedBy``."""
    row = get_row(services.table, client_id)
    if not row:
        return {"clientId": client_id, "complete": False, "skipped": "not found"}
    if row.get("status") == STATUS_REVOKED:
        return {"clientId": client_id, "complete": False, "skipped": "revoked"}
    try:
        mcp_gateway.update_allowed_clients(
            services.control, services.gateway_id, add=[client_id], deadline=deadline
        )
    except Exception as exc:  # noqa: BLE001 - left marked for the sweep
        _mark(
            services,
            client_id,
            set_values={"gatewayError": str(exc)},
            only_if_not_revoked=True,
        )
        return {"clientId": client_id, "complete": False, "errors": [f"gateway: {exc}"]}
    after = get_row(services.table, client_id)
    if not after or after.get("status") == STATUS_REVOKED:
        errors: List[str] = []
        try:
            mcp_gateway.update_allowed_clients(
                services.control,
                services.gateway_id,
                remove=[client_id],
                deadline=deadline,
            )
        except Exception as exc:  # noqa: BLE001 - the interceptor refuses it
            errors.append(f"gateway: {exc}")
        return {
            "clientId": client_id,
            "complete": False,
            "skipped": "revoked while being admitted",
            "errors": errors,
        }
    old_id = after.get(REVOKE_ON_ACTIVATION)
    if old_id:
        old = get_row(services.table, str(old_id))
        # Only the credential this one replaced, and only while it is still live.
        if (
            old
            and old.get("replacedBy") == client_id
            and old.get("status") != STATUS_REVOKED
        ):
            try:
                revoke_credential(
                    services,
                    str(old_id),
                    actor="mcp-credential-manager",
                    reason="rotated",
                    defer_cleanup=True,
                )
            except Exception as exc:  # noqa: BLE001 - retried by the sweep
                return {
                    "clientId": client_id,
                    "complete": False,
                    "errors": [f"revoke replaced {old_id}: {exc}"],
                }
    _mark(
        services,
        client_id,
        remove=(GATEWAY_PENDING, "gatewayError", REVOKE_ON_ACTIVATION),
        only_if_not_revoked=True,
    )
    return {"clientId": client_id, "complete": True, "errors": []}


def run_task(
    services: CredentialServices,
    task: str,
    client_id: str,
    *,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Run one of :data:`TASKS`, as ``services.defer`` scheduled it."""
    if task == TASK_FINISH_REVOCATION:
        return finish_revocation(services, client_id, deadline=deadline)
    if task == TASK_FINISH_GATEWAY_ADD:
        return finish_gateway_add(services, client_id, deadline=deadline)
    raise ValueError(f"Unknown MCP credential task: {task}")


def _pending_tasks(rows: Sequence[Mapping[str, Any]]):
    for row in rows:
        cid = str(row["clientId"])
        revoked = row.get("status") == STATUS_REVOKED
        if revoked and row.get(CLEANUP_PENDING):
            yield TASK_FINISH_REVOCATION, cid
        elif not revoked and (
            row.get(GATEWAY_PENDING) or row.get(REVOKE_ON_ACTIVATION)
        ):
            yield TASK_FINISH_GATEWAY_ADD, cid


#: The message key the web UI words the expiry notice with, in the reader's language
#: (``src/ui/src/components/inbox/server-messages.ts``).
EXPIRY_MESSAGE_KEY = "mcp.credentialExpiring"


def expiry_notice(row: Mapping[str, Any]) -> Dict[str, Any]:
    """The Inbox notice that a credential expires soon: its English title and body,
    and the message key and arguments the web UI words it with instead. The caller
    passes ``type_id`` itself, so the notification catalogue's producer check sees it."""
    name = str(row.get("name"))
    client_id = str(row["clientId"])
    expires_at = str(row["expiresAt"])
    return {
        "title": f"MCP credential {name} expires soon",
        "body": (
            f"The MCP credential {name} ({client_id}) expires on {expires_at}. "
            f"Rotate it on the MCP Configuration page to keep its callers working."
        ),
        "source": "mcp-credentials",
        "message_key": EXPIRY_MESSAGE_KEY,
        "message_args": {"name": name, "clientId": client_id, "expiresAt": expires_at},
    }


def sweep(
    services: CredentialServices,
    *,
    now: Optional[datetime] = None,
    seconds_left: Optional[Callable[[], float]] = None,
) -> Dict:
    """The daily pass: revoke credentials past their expiry, warn the creator of
    any expiring within ``EXPIRY_WARNING_DAYS`` once, put the gateway's client
    list in line with the registry, and finish work left marked
    (``cleanupPending`` on a revoked row, ``gatewayPending`` or
    ``revokeOnActivation`` on a live one), including the cleanup of the
    credentials this pass expired.

    Bounded end to end by ``seconds_left()``, keeping
    :data:`CLEANUP_RESERVE_SECONDS` in hand. Expiry writes only the authoritative
    row, which takes no gateway wait. The reconciliation then gets at most half of
    what is left, so the finishing work always gets the rest, and each finishing
    task's gateway wait is bounded by what is left when it starts. Work there was
    no time to start is handed to ``services.defer`` when it is set, and otherwise
    stays marked for the next pass; what was finished and what was left are in
    the result."""
    now = now or _now()

    def budget() -> Optional[float]:
        if seconds_left is None:
            return None
        return seconds_left() - CLEANUP_RESERVE_SECONDS

    expired, warned = [], []
    rows = _all_rows(services.table)
    for row in rows:
        if row.get("status") == STATUS_REVOKED:
            continue
        expires = _parse(row.get("expiresAt"))
        if not expires:
            continue
        if expires <= now:
            updated = _write_revoked(
                services, row["clientId"], actor="expiry-sweep", now=now
            )
            _audit(
                "revoke",
                "expiry-sweep",
                updated,
                reason=STATUS_EXPIRED,
                cleanup="sweep",
            )
            expired.append(row["clientId"])
        elif (
            expires - now <= timedelta(days=EXPIRY_WARNING_DAYS)
            and not row.get("expiryWarnedAt")
            and not row.get("replacedBy")
        ):
            if services.notify and row.get("createdBy"):
                services.notify(
                    type_id="mcp.credential_expiring",
                    **expiry_notice(row),
                    users=[str(row["createdBy"])],
                    dedupe_key=f"mcp-credential-expiry:{row['clientId']}",
                )
            services.table.update_item(
                Key={"clientId": row["clientId"]},
                UpdateExpression="SET expiryWarnedAt = :u",
                ExpressionAttributeValues={":u": _iso(now)},
            )
            warned.append(row["clientId"])
    left = budget()
    reconciled = _reconcile_gateway(
        services,
        rows,
        expired,
        deadline=None if left is None else time.monotonic() + max(0.0, left) / 2,
    )
    tasks = list(_pending_tasks(rows))
    tasks += [(TASK_FINISH_REVOCATION, str(cid)) for cid in expired]
    finished: List[str] = []
    unfinished: List[Dict[str, Any]] = []
    for task, cid in tasks:
        left = budget()
        if left is not None and left <= 0:
            handed_on = _defer(services, task, cid)
            unfinished.append(
                {
                    "clientId": cid,
                    "task": task,
                    "error": "no time; handed to a new invocation"
                    if handed_on
                    else "no time",
                }
            )
            continue
        deadline = None if left is None else time.monotonic() + left
        try:
            outcome = run_task(services, task, cid, deadline=deadline)
        except Exception as exc:  # noqa: BLE001 - reported, retried tomorrow
            outcome = {"complete": False, "errors": [str(exc)]}
        if outcome.get("complete"):
            finished.append(cid)
        elif not outcome.get("skipped"):
            unfinished.append(
                {
                    "clientId": cid,
                    "task": task,
                    "error": "; ".join(outcome.get("errors") or []),
                }
            )
    return {
        "expired": expired,
        "warned": warned,
        "reconciled": reconciled,
        "finished": finished,
        "unfinished": unfinished,
    }


def _reconcile_gateway(
    services: CredentialServices,
    rows: Sequence[Mapping[str, Any]],
    expired: List[str],
    *,
    deadline: Optional[float] = None,
) -> Dict[str, Any]:
    """Put the gateway's client list back in line with the registry: a write by a
    concurrent stale reader can drop a live credential's client or restore a
    revoked one. Disabled credentials stay listed, so enabling one again works at
    once; the interceptor refuses them meanwhile.

    The rows are the ones the sweep read when it started, so a credential created
    or revoked while it runs can be listed wrongly until the next day's sweep. A
    wrongly listed revoked credential is still refused by the interceptor and its
    app client is already gone; a wrongly unlisted new one is refused at the
    gateway until then. Only registry clients are ever added or removed."""
    revoked = [
        str(r["clientId"])
        for r in rows
        if r.get("status") == STATUS_REVOKED or r["clientId"] in expired
    ]
    live = [str(r["clientId"]) for r in rows if str(r["clientId"]) not in revoked]
    try:
        mcp_gateway.update_allowed_clients(
            services.control,
            services.gateway_id,
            add=live,
            remove=revoked,
            deadline=deadline,
        )
    except Exception as exc:  # noqa: BLE001 - reported, retried tomorrow
        logger.warning("MCP credential sweep could not reconcile the gateway: %s", exc)
        return {"ok": False, "error": str(exc)}
    return {"ok": True}


def revoke_all(
    services: CredentialServices,
    *,
    actor: str,
    now: Optional[datetime] = None,
    seconds_left: Optional[Callable[[], float]] = None,
) -> Dict[str, Any]:
    """Revoke every credential the registry holds, for the stack's own removal of
    the registry: a stack delete, a downgrade to a release without it, or MCP
    being switched off. The app clients, secrets and gateway entries were made at
    run time, so CloudFormation does not remove them, and a release without the
    registry has nothing that would refuse them.

    The steps run in order of what they stop: one gateway update takes every
    client off the gateway, so none of their tokens is accepted there; then each
    row is marked revoked; then each app client and secret is deleted. The last
    step stops while ``seconds_left()`` is under :data:`CLEANUP_RESERVE_SECONDS`,
    and what it did not reach is returned as ``unfinished``, so a Delete always
    has time to answer. A stack-owned client (``kind`` ``stack-default``) keeps
    its gateway entry and its app client: the release being returned to uses it.

    Best effort: failures are reported, never raised."""
    now = now or _now()
    every = _all_rows(services.table)
    rows = [r for r in every if r.get("status") != STATUS_REVOKED]
    errors: List[str] = []
    # A credential revoked earlier whose cleanup was deferred and has not finished
    # still has its app client and secret; nothing after this would remove them.
    unfinished_revocations = [
        r
        for r in every
        if r.get("status") == STATUS_REVOKED
        and r.get(CLEANUP_PENDING)
        and r.get("kind") != KIND_STACK_DEFAULT
    ]
    owned = [
        r for r in rows if r.get("kind") != KIND_STACK_DEFAULT
    ] + unfinished_revocations
    owned_ids = [str(r["clientId"]) for r in owned]
    if owned_ids:
        try:
            mcp_gateway.update_allowed_clients(
                services.control, services.gateway_id, remove=owned_ids
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"gateway: {exc}")
    for row in rows:
        try:
            services.table.update_item(
                Key={"clientId": row["clientId"]},
                UpdateExpression="SET enabled = :f, #st = :r, revokedAt = :u, "
                "revokedBy = :b, updatedAt = :u, updatedBy = :b",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={
                    ":f": False,
                    ":r": STATUS_REVOKED,
                    ":u": _iso(now),
                    ":b": actor,
                },
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"row {row['clientId']}: {exc}")
    unfinished: List[str] = []
    for row in owned:
        cid = str(row["clientId"])
        if seconds_left is not None and seconds_left() < CLEANUP_RESERVE_SECONDS:
            unfinished.append(cid)
            continue
        for what, call in (
            (
                "client",
                lambda: services.cognito.delete_user_pool_client(
                    UserPoolId=services.user_pool_id, ClientId=cid
                ),
            ),
            (
                "secret",
                lambda: services.secrets.delete_secret(
                    SecretId=secret_name(services.stack_name, cid),
                    RecoveryWindowInDays=SECRET_RECOVERY_DAYS,
                ),
            ),
        ):
            try:
                call()
            except Exception as exc:  # noqa: BLE001
                if _already_gone(exc):
                    continue
                if what == "secret" and _secret_scheduled_for_deletion(services, cid):
                    continue
                errors.append(f"{what} {cid}: {exc}")
        _audit("revoke", actor, {**row, "enabled": False}, reason="registry-removed")
    return {
        "revoked": [str(r["clientId"]) for r in rows],
        "errors": errors,
        "unfinished": unfinished,
    }


# --- resolving a token from a credential --------------------------------------------


def caller_from_row(
    row: Optional[Mapping[str, Any]],
    *,
    now: Optional[datetime] = None,
    environ: Optional[Mapping[str, str]] = None,
):
    """The MCP principal a credential row describes, or a refusal.

    Unknown, revoked, disabled and expired are each refused. The scope is the row's,
    judged against the current mode: a credential with no scope where an unscoped
    caller is denied resolves to the scope no profile matches, and an Admin
    credential there is refused, so a mode switched on after a credential was
    created narrows it at once rather than at its next edit."""
    from idp_common import mcp_access

    now = now or _now()
    if not row:
        raise mcp_access.refusal("this client is not permitted to use the MCP server.")
    status = status_of(row, now)
    if status != STATUS_ACTIVE:
        raise mcp_access.refusal(f"this MCP credential is {status}.")
    role = str(row.get("role") or "")
    if role not in ROLES:
        raise mcp_access.refusal("this MCP credential has no valid role.")
    scope = normalize_scope(row.get("allowedConfigVersions"))
    if unscoped_is_denied(environ):
        if role == "Admin":
            raise mcp_access.refusal(
                "an Admin MCP credential is not available under tenant isolation."
            )
        if scope is None:
            scope = [STRICT_UNSCOPED_DENY]
    if role == "Admin":
        scope = None
    return mcp_access.Caller(
        kind="service",
        id=str(row.get("clientId") or ""),
        name=str(row.get("name") or ""),
        roles=[role],
        scope=scope,
        tenant=row.get("tenant") or None,
        write_tools=bool(row.get("writeTools")) and role in WRITE_ROLES,
    )


def touch_last_used(table: Any, client_id: str, now: Optional[datetime] = None):
    """Record use at most once per ``LAST_USED_RESOLUTION``. Never raises."""
    now = now or _now()
    try:
        table.update_item(
            Key={"clientId": client_id},
            UpdateExpression="SET lastUsedAt = :n",
            ConditionExpression=(
                "attribute_exists(clientId) AND "
                "(attribute_not_exists(lastUsedAt) OR lastUsedAt < :cut)"
            ),
            ExpressionAttributeValues={
                ":n": _iso(now),
                ":cut": _iso(now - LAST_USED_RESOLUTION),
            },
        )
    except Exception:  # noqa: BLE001 - the condition failing is the common case
        pass


# --- the stack-created client ---------------------------------------------------------

#: The name the stack-created client-credentials client is listed under.
STACK_DEFAULT_NAME = "Default (stack-created)"
KIND_STACK_DEFAULT = "stack-default"


def register_stack_default(
    table: Any,
    client_id: str,
    *,
    secret_arn: str,
    environ: Optional[Mapping[str, str]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Record the stack-created client as a credential, once.

    It keeps the access every caller of that client had before credentials existed:
    an Author with no configuration scope and write tools on. Where an unscoped
    caller is denied (strict isolation, or tenants granted by an IdP claim or an
    entitlement system) that access is exactly what the mode forbids, so it is
    registered **disabled** until an Admin gives it a tenant's profiles and enables
    it on the MCP Configuration page.

    An existing row is left as it is: an Admin may have narrowed, disabled or
    revoked it, and a stack update must not undo that.
    """
    now = now or _now()
    existing = get_row(table, client_id)
    if existing:
        return existing
    enabled = not unscoped_is_denied(environ)
    row = {
        "clientId": client_id,
        "name": STACK_DEFAULT_NAME,
        "role": "Author",
        "writeTools": True,
        "enabled": enabled,
        "status": STATUS_ACTIVE if enabled else STATUS_DISABLED,
        "kind": KIND_STACK_DEFAULT,
        "createdBy": "stack",
        "createdAt": _iso(now),
        "secretArn": secret_arn,
    }
    try:
        table.put_item(Item=row, ConditionExpression="attribute_not_exists(clientId)")
    except Exception as exc:  # noqa: BLE001 - a concurrent create wins
        if "ConditionalCheckFailed" not in str(exc):
            raise
        return get_row(table, client_id) or row
    _audit("register-stack-default", "stack", row)
    return row


def remove_stack_default(table: Any, client_id: str) -> bool:
    """Delete the stack-created client's row, and only that kind of row."""
    try:
        table.delete_item(
            Key={"clientId": client_id},
            ConditionExpression="kind = :k",
            ExpressionAttributeValues={":k": KIND_STACK_DEFAULT},
        )
        return True
    except Exception as exc:  # noqa: BLE001
        if "ConditionalCheckFailed" in str(exc):
            return False
        raise
