"""Pre-token-generation Lambda trigger to map external IdP groups to Cognito groups.

The group claim arrives as the `custom:idp_groups` user-pool attribute, written by
Cognito's identity-provider AttributeMapping at each federated sign-in. That
attribute is `Mutable: true` and — when it is IdP-mapped — must also be listed in
the app client's `WriteAttributes` (Cognito writes mapped attributes *as the app
client*, and fails the sign-in if it lacks write access). A user's own access token
can therefore write it via `UpdateUserAttributes`.

Two checks keep a self-set value from granting groups:

1. **Provenance.** The user must be federated through the configured provider
   (`EXTERNAL_IDP_NAME`). Provenance comes from the Cognito-managed `identities`
   attribute read back via `AdminGetUser`, which no client can write. A native
   user who sets `custom:idp_groups` on themselves has no `identities` entry and
   is ignored.
2. **Freshness.** Only a fresh sign-in is honoured, never a token refresh. At a
   fresh federated sign-in Cognito has just rewritten the mapped attribute from
   the assertion, so the value read here is the IdP's. On a refresh the stored
   attribute may be whatever the user last wrote, so the mapping is skipped and
   the token carries the group membership already synced to Cognito.

Both checks fail closed: anything unverified returns the event untouched, which
leaves existing group membership alone and adds no token override.

Residual risk: a user who is *already* federated through the trusted provider can
self-set the attribute, and if their IdP later omits the group claim on a fresh
sign-in, Cognito may leave the self-set value in place for this trigger to read.
Assert the group claim for every federated user in the IdP to avoid that. See
docs/external-idp.md.

Tenant grants (``TenantGrantSource=IdpClaim``)
---------------------------------------------

The same claim can also grant the user a tenant. Its values are matched against
each tenant declaration's ``grantedBy`` values (opaque strings: an Entra app-role
value such as ``tenant.acme``, an Okta group name) and the user's configuration
scope is written to exactly that tenant's profile pattern, or to the scope no
profile matches when the claim grants no tenant or more than one. That happens
under the same two checks as the group mapping -- a fresh sign-in, federated
through the configured provider -- because the claim is equally user-writable on a
refresh. An Admin is left alone: the role is cross-tenant by design.

It fails the sign-in rather than leave a stale scope in place: if the tenant
declarations cannot be read or the scope cannot be written, this raises, and
Cognito refuses the token. Signing in with the tenant the IdP granted *yesterday*
is the failure this exists to prevent, so a retry is the right answer for the user.

In every other ``TenantGrantSource`` the trigger behaves exactly as it did before
tenant grants existed and imports nothing from ``idp_common``.
"""

import json
import logging
import os

import boto3

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

cognito = boto3.client("cognito-idp")

# Mapping: external IdP group name -> Cognito group name
GROUP_MAPPING = {}
for env_key, cognito_group in [
    ("ADMIN_GROUP_NAME", "Admin"),
    ("AUTHOR_GROUP_NAME", "Author"),
    ("REVIEWER_GROUP_NAME", "Reviewer"),
    ("ANNOTATOR_GROUP_NAME", "Annotator"),
    ("VIEWER_GROUP_NAME", "Viewer"),
    # A permission, not a role: never a persona (see _PERSONA_ORDER).
    ("PIIREVEALER_GROUP_NAME", "PiiRevealer"),
]:
    idp_group = os.environ.get(env_key, "").strip()
    if idp_group:
        GROUP_MAPPING[idp_group] = cognito_group

COGNITO_GROUPS = set(GROUP_MAPPING.values())

# Groups that grant a permission rather than a role. They are synced like any
# mapped group, but they are never a persona and never count as "the claim maps
# to a role": a user whose claim maps only to one of them can use nothing.
CAPABILITY_GROUPS = frozenset({"PiiRevealer"})

# Name of the Cognito identity provider whose assertions may grant groups. Set
# from the ExternalIdPName stack parameter. Empty means no provider is trusted,
# in which case no sign-in can be granted groups.
EXTERNAL_IDP_NAME = os.environ.get("EXTERNAL_IDP_NAME", "").strip()

# Persona recorded on a UsersTable row this trigger creates, most privileged first.
_PERSONA_ORDER = ("Admin", "Author", "Reviewer", "Annotator", "Viewer")


def grants_tenants_from_claim():
    """Whether this stack runs with ``TenantGrantSource=IdpClaim``.

    Read per call so a test can set it. Compared literally rather than through
    ``idp_common`` so that every other mode imports nothing new.
    """
    return os.environ.get("TENANT_GRANT_SOURCE", "Manual") == "IdpClaim"


def load_tenants():
    """The tenant declarations. Raises when they cannot be read."""
    from idp_common.config.tenants import TenantStore

    table_name = os.environ["CONFIGURATION_TABLE_NAME"]
    return TenantStore(boto3.resource("dynamodb").Table(table_name)).list()


def apply_claim_grant(user_attributes, username, idp_groups, target_groups, tenants):
    """Write the tenant the claim grants. Raises on any failure, failing the sign-in."""
    from idp_common.config.tenants import (
        GRANT_REFUSED,
        eligible_tenant_ids,
        resolve_grants,
    )
    from idp_common.user_scope import (
        SCOPE_SOURCE_IDP,
        apply_tenant_grant,
        clear_granted_scope,
        tenant_selection_enabled,
    )

    users_table = boto3.resource("dynamodb").Table(os.environ["USERS_TABLE_NAME"])
    if "Admin" in target_groups:
        # No tenant is written for an Admin, and one the claim granted before the
        # promotion is removed: nothing else may edit it under IdpClaim.
        logger.info(f"User {username} is an Admin; no tenant scope is written")
        return clear_granted_scope(
            users_table,
            email=str(user_attributes.get("email") or ""),
            cognito_sub=str(user_attributes.get("sub") or ""),
            source=SCOPE_SOURCE_IDP,
        )
    resolution = resolve_grants(idp_groups, tenants)
    # TenantSelection=UserSelect: a user the claim grants two or more tenants is still
    # granted none here (the scope below is the deny marker), but the tenants are
    # recorded so the user can choose one after signing in. Written only from this
    # trusted fresh sign-in, and emptied for a user with fewer than two, so a list
    # left by an earlier sign-in cannot outlive the grant that produced it.
    eligible = None
    if tenant_selection_enabled():
        granted = eligible_tenant_ids(idp_groups, tenants)
        eligible = granted if len(granted) >= 2 else []
    if resolution["outcome"] == GRANT_REFUSED:
        if eligible:
            logger.info(
                f"User {username} is granted tenants {eligible}; no tenant is active "
                f"until they choose one"
            )
        else:
            logger.warning(
                f"Granting no tenant to user {username}: {resolution['reason']}"
            )
    persona = next((p for p in _PERSONA_ORDER if p in target_groups), "Viewer")
    result = apply_tenant_grant(
        users_table,
        email=str(user_attributes.get("email") or ""),
        cognito_sub=str(user_attributes.get("sub") or ""),
        resolution=resolution,
        source=SCOPE_SOURCE_IDP,
        persona_for_new_row=persona,
        eligible_tenants=eligible,
        # A claim that maps to no role gives the user no Cognito group, so a new row
        # would list someone who cannot use the app under a persona they do not
        # hold. An existing row is still rewritten, which is how an emptied claim
        # revokes a tenant.
        create_missing=bool(target_groups),
    )
    if target_groups and result and result.get("action") == "admin-unchanged":
        # The claim maps to an ordinary role, so the handler below moves the user
        # out of Admin in Cognito, but the stored row still says Admin and the writer
        # never scopes an Admin row. Nothing resyncs a stored persona, so the user
        # stays unscoped and, under IdpClaim, is denied everywhere. Name the mismatch
        # and the remedy rather than leave a silent denial. A claim mapping to no
        # role is left out: the handler then changes no groups, so neither the
        # denial nor the remedy below would hold.
        logger.warning(
            f"User {username} is stored as Admin but their claim maps to "
            f"{sorted(target_groups)}, so no tenant was granted and they are "
            f"denied. Delete the user in User Management; their next sign-in "
            f"recreates the record from the claim."
        )
    return result


# Trigger sources that represent a fresh sign-in, where Cognito has just applied
# the provider's AttributeMapping. TokenGeneration_RefreshTokens is deliberately
# absent: a refresh re-reads whatever is stored on the user, which the user may
# have written themselves. Anything not listed is treated as untrusted.
FRESH_SIGN_IN_TRIGGERS = frozenset(
    {
        "TokenGeneration_HostedAuth",
        "TokenGeneration_Authentication",
        "TokenGeneration_NewPasswordChallenge",
        "TokenGeneration_AuthenticateDevice",
    }
)


def parse_idp_groups(idp_groups_raw):
    """Parse IdP groups from various formats: JSON array, comma-separated, or single value."""
    if not idp_groups_raw or not idp_groups_raw.strip():
        return []

    idp_groups_raw = idp_groups_raw.strip()
    if idp_groups_raw.startswith("["):
        try:
            return json.loads(idp_groups_raw)
        except Exception:
            return [g.strip().strip('"') for g in idp_groups_raw.strip("[]").split(",")]
    else:
        return [g.strip() for g in idp_groups_raw.split(",")]


def is_federated_via_configured_idp(user_pool_id, username):
    """Return True only if `username` is linked to the configured IdP.

    Reads the Cognito-managed `identities` attribute through AdminGetUser rather
    than trusting the trigger event, so the answer comes from a field no client
    can write. Any failure — no configured provider, API error, unparseable
    value — returns False so the caller skips the mapping.
    """
    if not EXTERNAL_IDP_NAME:
        logger.warning(
            "EXTERNAL_IDP_NAME is not set; refusing to map groups for any sign-in"
        )
        return False

    try:
        response = cognito.admin_get_user(UserPoolId=user_pool_id, Username=username)
    except Exception as e:
        logger.error(f"Failed to read user {username} for provenance check: {e}")
        return False

    raw_identities = ""
    for attr in response.get("UserAttributes", []):
        if attr.get("Name") == "identities":
            raw_identities = attr.get("Value", "")
            break

    if not raw_identities:
        logger.warning(
            f"User {username} has no federated identities; ignoring custom:idp_groups"
        )
        return False

    try:
        identities = json.loads(raw_identities)
    except Exception as e:
        logger.error(f"Could not parse identities for user {username}: {e}")
        return False

    if not isinstance(identities, list):
        logger.error(f"Unexpected identities shape for user {username}")
        return False

    for identity in identities:
        if (
            isinstance(identity, dict)
            and identity.get("providerName") == EXTERNAL_IDP_NAME
        ):
            return True

    logger.warning(
        f"User {username} is not federated through '{EXTERNAL_IDP_NAME}'; "
        "ignoring custom:idp_groups"
    )
    return False


def handler(event, context):
    """Handle pre-token-generation trigger from Cognito."""
    trigger_source = event.get("triggerSource")
    logger.info(f"Pre-token trigger source: {trigger_source}")

    # Extract user pool ID from the event (avoids circular CloudFormation dependency)
    user_pool_id = event.get("userPoolId", "")
    username = event.get("userName", "")
    user_attributes = event.get("request", {}).get("userAttributes", {})
    idp_groups_raw = user_attributes.get("custom:idp_groups", "")
    grant_from_claim = grants_tenants_from_claim()

    # With tenants granted from the claim, an empty claim is an answer too (no
    # tenant), so it continues to the checks below instead of returning here.
    if not idp_groups_raw and not grant_from_claim:
        logger.info(f"No IdP groups claim for user {username}")
        return event

    # A refresh re-reads the stored attribute, which the user's own access token
    # may have written. Only a fresh sign-in has just had it rewritten from the
    # provider's assertion.
    if trigger_source not in FRESH_SIGN_IN_TRIGGERS:
        logger.info(
            f"Trigger source {trigger_source} is not a fresh sign-in; "
            f"leaving groups for user {username} unchanged"
        )
        return event

    if not is_federated_via_configured_idp(user_pool_id, username):
        return event

    idp_groups = parse_idp_groups(idp_groups_raw)
    logger.info(f"User {username} IdP groups: {idp_groups}")

    # Determine target Cognito groups from mapping
    target_groups = {GROUP_MAPPING[g] for g in idp_groups if g in GROUP_MAPPING}

    # An Admin is never granted a tenant, so the declarations are not read for one:
    # a read failure would otherwise fail the sign-in of the role that can fix it.
    read_tenants = grant_from_claim and "Admin" not in target_groups
    tenants = load_tenants() if read_tenants else []
    grant_values = {g for t in tenants for g in t.get("grantedBy") or []}
    unmapped_groups = [
        g for g in idp_groups if g not in GROUP_MAPPING and g not in grant_values
    ]

    if grant_from_claim:
        apply_claim_grant(
            user_attributes,
            username,
            idp_groups,
            target_groups - CAPABILITY_GROUPS,
            tenants,
        )

    # Name every discarded claim value. Without this a claim carrying one mapped
    # name plus an unmapped one produced no diagnostic at all: the warning below
    # is skipped because target_groups is non-empty, so the role the operator
    # expected went missing with nothing to point at. Group names only — never
    # the token or the whole claim set.
    if unmapped_groups:
        logger.warning(
            f"Ignoring IdP group(s) with no Cognito mapping for user "
            f"{username}: {unmapped_groups}. Set the matching "
            f"ExternalIdP*GroupName stack parameter to map them."
        )

    if not target_groups:
        logger.warning(
            f"No matching Cognito groups for user {username} with IdP groups {idp_groups}"
        )
        return event

    # Get current Cognito groups for user
    try:
        response = cognito.admin_list_groups_for_user(
            UserPoolId=user_pool_id, Username=username
        )
        current_groups = {g["GroupName"] for g in response.get("Groups", [])}
    except Exception as e:
        logger.error(f"Failed to list groups for user {username}: {e}")
        return event

    # Add user to target groups they are not already in
    for group in target_groups - current_groups:
        try:
            cognito.admin_add_user_to_group(
                UserPoolId=user_pool_id, Username=username, GroupName=group
            )
            logger.info(f"Added user {username} to group {group}")
        except Exception as e:
            logger.error(f"Failed to add user {username} to group {group}: {e}")

    # Remove user from managed groups they should no longer be in
    for group in (current_groups & COGNITO_GROUPS) - target_groups:
        try:
            cognito.admin_remove_user_from_group(
                UserPoolId=user_pool_id, Username=username, GroupName=group
            )
            logger.info(f"Removed user {username} from group {group}")
        except Exception as e:
            logger.error(f"Failed to remove user {username} from group {group}: {e}")

    logger.info(f"User {username} group sync complete. Groups: {target_groups}")

    # Inject groups into the token so they are available immediately on first
    # sign-in, rather than only from the second token onwards.
    #
    # BOTH response keys are emitted because the key Cognito reads depends on the
    # pool's PreTokenGenerationConfig.LambdaVersion, and the two names are not
    # interchangeable:
    #   V1_0        -> claimsOverrideDetails
    #   V2_0/V3_0   -> claimsAndScopeOverrideDetails
    # The template registers the trigger with `PreTokenGeneration:`, which is
    # V1_0, so emitting only the V2 name meant the override was silently ignored
    # and a first sign-in produced a token with no group claim. Cognito ignores a
    # key it does not recognise, so writing both is safe and survives a later
    # move to V2_0/V3_0.
    # A capability group this trigger does not manage (PiiRevealer with no IdP
    # claim mapped to it, so assigned by hand) is kept in the token: the override
    # replaces the whole claim, and dropping it would withhold a membership the
    # user still holds in Cognito until the next refresh.
    hand_assigned = (current_groups & CAPABILITY_GROUPS) - COGNITO_GROUPS
    token_groups = sorted(target_groups | hand_assigned)
    group_override = {"groupOverrideDetails": {"groupsToOverride": token_groups}}
    event.setdefault("response", {})
    event["response"]["claimsOverrideDetails"] = group_override
    event["response"]["claimsAndScopeOverrideDetails"] = group_override

    return event
