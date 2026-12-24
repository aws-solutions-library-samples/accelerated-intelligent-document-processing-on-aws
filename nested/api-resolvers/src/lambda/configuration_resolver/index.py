# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import copy
import json
import logging
import os
import re
from types import SimpleNamespace

import boto3
from pydantic import ValidationError

from idp_common.api_adapter import caller_error_text
from idp_common.cognito_groups import groups_from_claim
from idp_common.config.admin_settings import (
    admin_only_setting_changes,
    mark_admin_only_schema,
)
from idp_common.config.attribute_mappings import AttributeMappingStore
from idp_common.config.attribute_mappings import find_matches as find_attribute_matches
from idp_common.config.attribute_mappings import (
    mapping_rejection_reason as attribute_mapping_rejection_reason,
)
from idp_common.config.configuration_manager import (
    NO_CREATE,
    ConfigurationConflictError,
    ConfigurationManager,
    ConfigurationValidationError,
)
from idp_common.config.constants import (
    CONFIG_TYPE_CONFIG,
    CONFIG_TYPE_DEFAULT_MODEL_CONFIG_LIMITS,
    CONFIG_TYPE_DEFAULT_PRICING,
    CONFIG_TYPE_SCHEMA,
    DEFAULT_VERSION,
    RESERVED_VERSION_NAMES,
)
from idp_common.config.flags import blueprint_mode_value, flag_is_true
from idp_common.config.hook_function_names import check_hook_function_names
from idp_common.config.hook_reachability import InertGatingHookError
from idp_common.config.migrations import migrate_config
from idp_common.config.models import IDPConfig, ModelConfigLimitsConfig, PricingConfig
from idp_common.config.prefix_mappings import (
    DEFAULT_HISTORY_PAGE,
    DEFAULT_PRECEDENCE,
    MAX_HISTORY_PAGE,
    PRECEDENCE_VALUES,
    PrefixMappingConflict,
    PrefixMappingStore,
    description_rejection_reason,
    find_match,
    prefix_rejection_reason,
    resolve_config_assignment,
)
from idp_common.config.revisions import RevisionNotRecordedError
from idp_common.config.routing_models import (
    DEFAULT_TABLE_ID,
    RoutingCondition,
    RoutingConfig,
)
from idp_common.config.routing_references import (
    DEFAULT_PROFILES_PER_PAGE,
    find_queue_references,
)
from idp_common.config.routing_validation import check_routing_condition
from idp_common.config.rule_specificity import find_document_specific_rules
from idp_common.config.tenants import (
    TenantConflict,
    TenantStore,
    ingest_rejection_reason,
    is_strict_isolation,
    mapping_rejection_reason,
    mappings_rejection_reason,
    stored_scopes,
    stored_scopes_rejection_reason,
)
from idp_common.config_scope import (
    STRICT_UNSCOPED_DENY,
    ScopeLookupError,
    caller_email_from_claims,
    caller_sub_from_claims,
    resolve_allowed_config_versions,
    scope_allows,
)
from idp_common.decision_tables.dmn import MAX_DMN_BYTES
from idp_common.decision_tables.models import DecisionTableError
from idp_common.document_attributes import (
    AttributeValidationError,
    validate_attributes,
)
from idp_common.metering_units import declared_free_units
from idp_common.review_queues import routing_dmn
from idp_common.review_queues.queue_defs import production_queue_lookup
from idp_common.review_queues.store import create_review_store
from idp_common.user_scope import tenant_grant_source
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)

# DynamoDB resource for user scope lookups
_dynamodb = boto3.resource("dynamodb")

# User scope cache (TTL-based, per Lambda container)
_user_scope_cache = {}
_USER_SCOPE_CACHE_TTL = 60  # seconds

# Lazy-initialized RuleTranslator (reused across requests within same container)
_rule_translator = None

# Review queues: None when HITL_TABLE_NAME is unset (a stack with no review
# table), in which case a routing rule's queue is checked for its form only.
_REVIEW_STORE = create_review_store()


def _admin_settings_write_guard(is_admin, check_function_names=True):
    """A ``WriteGuard`` that lets only an Admin change a profile's Admin-only settings.

    Routing and the human-review gate decide which documents people review, and
    the pipeline hooks, LambdaHook and decision-model functions, malware-scan
    policy and value protection decide what the pipeline's own roles invoke and
    which safety policy a document is held to. Those settings are Admin-only
    (``idp_common.config.admin_settings`` lists them) while the rest of a profile
    stays editable by an Author. The guard compares them before and after the
    write, so it holds for every way a save can change them: an edit, a restored
    revision, a reset to default, a Save as. A profile with nothing stored
    compares against the built-in defaults.

    With ``check_function_names``, for every caller, Admin or not, it then refuses
    a save that sets or changes a LambdaHook or decision-model function to one the
    pipeline cannot invoke (``idp_common.config.hook_function_names``), rather than
    letting the profile fail on its first document. A revision restore and a Reset
    to default pass it off, as they skip the manager's other cross-field refusals:
    both compare against a configuration other than the one being edited, so the
    rule would re-check a stored value, and they are the ways out of a bad profile.
    The function call still refuses such a name.
    """

    def guard(before, after, profile):
        if not is_admin:
            _refuse_admin_only_changes(before, after, profile)
        if check_function_names:
            check_hook_function_names(before, after)

    return guard


def _refuse_admin_only_changes(before, after, profile):
    """Raise ``PermissionError`` when the save changes an Admin-only setting."""
    changed = admin_only_setting_changes(before, after)
    if not changed:
        return
    logger.warning(
        f"Rejecting a change to Admin-only settings of profile '{profile}' "
        f"({', '.join(changed)}): the caller is not an Admin"
    )
    if "routing" in changed:
        others = [path for path in changed if path != "routing"]
        raise PermissionError(
            "ROLE: only Admins can change routing rules"
            + (f", or these settings: {', '.join(others)}" if others else "")
        )
    raise PermissionError(
        "ROLE: only Admins can change these settings: " + ", ".join(changed)
    )


def _assert_may_write_profile(manager, caller, profile, creator_scope=NO_CREATE):
    """Refuse (403) a non-Admin write to a profile only an Admin may write.

    See ``ConfigurationManager.profile_write_check`` for which profiles those
    are. ``creator_scope`` is the caller's resolved configuration scope on a route
    that may create a profile (a save); without it a profile that does not exist
    yet is refused, as on a restore or a label. Returns whether the profile
    existed when checked, or ``None`` for an Admin, who is never looked up.
    """
    if caller["is_admin"]:
        return None
    check = manager.profile_write_check(profile, creator_scope)
    if check.refusal:
        logger.warning(f"Rejecting a write to profile '{profile}': {check.refusal}")
        raise PermissionError(f"ROLE: {check.refusal}")
    return check.exists


def _scope_hint(allowed_versions):
    """`` (entries). Ask an Admin ...`` naming the caller's own scope, or ``""``.

    Empty for an unrestricted caller and for one whose scope is the strict
    isolation sentinel, which names nothing a user could act on.
    """
    entries = [
        entry
        for entry in (allowed_versions or [])
        if isinstance(entry, str) and entry and entry != STRICT_UNSCOPED_DENY
    ]
    if not entries:
        return ""
    return f" ({', '.join(entries)}). Ask an Admin to add a scope entry that covers it"


def _routing_queue_lookup():
    """Looks up a production review queue by id, or ``None`` with no review table.

    See ``production_queue_lookup`` for what is read and what counts as a queue.
    """
    if _REVIEW_STORE is None:
        return None
    return production_queue_lookup(_REVIEW_STORE.queue_defs)


def _get_caller_info(event):
    """Extract caller's email and groups from the resolver event identity.

    ``email`` is the config-version scope lookup key and comes from the ``email``
    claim alone — see ``caller_email_from_claims``. ``username`` keeps its
    fallback chain because it is not a scope key; it is only logged and used for
    display.
    """
    identity = event.get("identity", {})
    claims = identity.get("claims", {})
    groups = groups_from_claim(claims.get("cognito:groups"))
    username = claims.get("cognito:username", "") or claims.get("sub", "")
    email = caller_email_from_claims(claims)
    # The immutable Cognito sub, the config-version scope lookup's PREFERRED key.
    # It is not a fallback for the email: the two go to disjoint key spaces on the
    # UsersTable. See caller_sub_from_claims.
    caller_sub = caller_sub_from_claims(claims)
    return {
        "email": email,
        "sub": caller_sub,
        "username": username,
        "groups": groups,
        "is_admin": "Admin" in groups,
        "is_author": "Author" in groups,
    }


# Defense-in-depth RBAC. The GraphQL schema restricts these fields via
# @aws_cognito_user_pools(cognito_groups), but we enforce the required group
# server-side so a non-privileged caller can never reach a write operation even
# if the schema directive is missing/misconfigured. Maps each operation to the
# Cognito groups permitted to invoke it.
_OPERATION_REQUIRED_GROUPS = {
    # Admin-only writes
    "deleteConfigVersion": {"Admin"},
    # Deleting a revision destroys history, so it stays Admin-only — the same
    # boundary deleteDocumentVersion draws.
    "deleteConfigProfileRevision": {"Admin"},
    "updatePricing": {"Admin"},
    "restoreDefaultPricing": {"Admin"},
    "updateModelConfigLimits": {"Admin"},
    "restoreDefaultModelConfigLimits": {"Admin"},
    # A config prefix mapping ASSIGNS a Configuration Profile to everything landing
    # under an S3 prefix, and a document's profile is the document-visibility
    # partition for every scoped user. So writing one decides who can see those
    # documents — which puts it on the same side of the line as minting a profile,
    # not on the side of editing a profile's content. An Author-writable mapping
    # would let a scoped Author route documents into, or out of, another user's
    # scope with no audit trail.
    "putConfigPrefixMapping": {"Admin"},
    "deleteConfigPrefixMapping": {"Admin"},
    # The LIST is Admin-only and deliberately NOT scope-filtered: the mapping set is
    # a statement of the deployment's routing policy, and a partially-filtered view
    # of a longest-prefix rule is actively misleading — you cannot tell which
    # mapping wins when some of them are hidden from you.
    "listConfigPrefixMappings": {"Admin"},
    # The change history, Admin-only on the same grounds as the list it explains:
    # every record carries a whole mapping entry before and after, so it is the
    # routing policy plus who set it, including for mappings since deleted.
    "listConfigPrefixMappingHistory": {"Admin"},
    # Attribute mappings (#1851): Admin-only on the same grounds as prefix mappings.
    "listConfigAttributeMappings": {"Admin"},
    "putConfigAttributeMapping": {"Admin"},
    "deleteConfigAttributeMapping": {"Admin"},
    # Tenant declarations: Admin-only on the same grounds as mapping CRUD. A
    # declaration decides which prefixes and profiles a scoped user may be
    # confined to, and the list is the deployment's isolation policy.
    "listTenants": {"Admin"},
    "putTenant": {"Admin"},
    "deleteTenant": {"Admin"},
    # Which profiles' routing rules name a review queue: shown to an Admin who is
    # about to delete or disable it. It reads every profile, so it is Admin-only
    # like the queue operations themselves.
    "getReviewQueueReferences": {"Admin"},
    # Admin + Author writes
    "updateConfiguration": {"Admin", "Author"},
    "setActiveVersion": {"Admin", "Author"},
    "generateRuleJson": {"Admin", "Author"},
    # Revisions are CONTENT, not access-control objects: an Author scoped to a
    # profile may move its content freely. Only minting a new profile (a new
    # RBAC object, via saveAsVersion) stays Admin-only.
    "restoreConfigProfileRevision": {"Admin", "Author"},
    "labelConfigProfileRevision": {"Admin", "Author"},
    # The profile list, scope-filtered (handle_get_config_versions). Reviewer and
    # Annotator are included for the profile pickers of the pages they work on; a row
    # names a profile and its metadata, never its configuration.
    "getConfigVersions": {"Admin", "Author", "Viewer", "Reviewer", "Annotator"},
    # Annotator included so the annotate view can populate its class dropdown, and
    # ONLY for that: the response is reduced to the class vocabulary for a caller who
    # is not otherwise entitled to the configuration. See _class_vocabulary_only.
    "getConfigVersion": {"Admin", "Author", "Viewer", "Annotator", "Reviewer"},
    # Not Annotator: revision history serves no annotator flow, and unlike
    # getConfigVersion there is no reduced payload for it to receive.
    "listConfigProfileRevisions": {"Admin", "Author", "Viewer"},
    "getConfigProfileRevision": {"Admin", "Author", "Viewer"},
    # The dry run. Readable by the roles that can upload, because it answers
    # "what will happen to this key?" — the single most useful affordance here, and
    # the one that makes a longest-prefix rule checkable before it is live. It is
    # SCOPE-FILTERED rather than Admin-only: returning the profile a key resolves to
    # would otherwise be a profile-name enumeration oracle for a scoped caller, and
    # profile names are access-controlled (getConfigVersions is scope-filtered for
    # exactly this reason). See handle_resolve_prefix_mapping.
    "resolveConfigPrefixMapping": {"Admin", "Author"},
    "getPricing": {"Admin", "Author", "Viewer"},
    "getModelConfigLimits": {"Admin", "Author", "Viewer"},
    "listConfigurationLibrary": {"Admin", "Author", "Viewer"},
    "getConfigurationLibraryFile": {"Admin", "Author", "Viewer"},
    # A conversion between a routing section and DMN XML. It reads and writes
    # nothing: what goes in comes from the caller and what comes out goes back to
    # them, so everyone who can open a configuration may use it.
    "convertRoutingDmn": {"Admin", "Author", "Viewer"},
    # The routing condition editor's Validate: the check Save runs on one condition,
    # over the classes the caller sends. It reads and writes nothing, and is
    # Admin-only like testRoutingTable, because only an Admin edits routing.
    "validateRoutingCondition": {"Admin"},
}

#: ``validateRoutingCondition``'s input bounds: the condition as JSON, and the
#: classes plus policy classes together.
MAX_CONDITION_CHECK_BYTES = 4 * 1024
MAX_CONDITION_CLASSES_BYTES = 1024 * 1024

#: ``convertRoutingDmn``'s two directions.
_TO_DMN = "to_dmn"
_FROM_DMN = "from_dmn"


# Groups entitled to the configuration in full.
_FULL_CONFIG_GROUPS = {"Admin", "Author", "Viewer"}

# The only keys the class dropdown reads: a class names itself with `$id` or
# `x-aws-idp-document-type` (post-migration) or `name` (pre-migration), and may carry
# a description. Mirrors getConfigClassOptions in
# src/ui/src/components/common/config-class-options.ts.
_CLASS_VOCABULARY_KEYS = ("$id", "x-aws-idp-document-type", "name", "description")


def _class_vocabulary_only(config):
    """Reduce a configuration payload to just its class names and descriptions.

    An Annotator needs the class list to correct a misclassified section — the write
    side of that, ``reextractTestSetDocument``, has always accepted them. Without the
    list the dropdown had nothing to offer and the UI fell back to a free-text box,
    handing the role least able to know the vocabulary an unconstrained field; a class
    no config defines yields a section with no schema and so no extracted fields.

    Granting Annotator the whole configuration would have exposed prompts, model ids
    and every other setting to the lowest-privilege role, and moving the class list
    onto ``getAnnotationQueue`` would have needed a config-table grant for a Lambda
    that has none. Reducing the response here needs neither.

    Anything not recognised is dropped rather than passed through, so a future config
    key cannot leak by default.
    """
    classes = config.get("classes") if isinstance(config, dict) else None
    if not isinstance(classes, list):
        return {}
    reduced = []
    for cls in classes:
        if not isinstance(cls, dict):
            continue
        keep = {k: cls[k] for k in _CLASS_VOCABULARY_KEYS if k in cls}
        if keep:
            reduced.append(keep)
    return {"classes": reduced}


def _enforce_operation_group(operation, caller):
    """Raise if the caller is not in a group permitted to run this operation."""
    required = _OPERATION_REQUIRED_GROUPS.get(operation)
    if required is None:
        return
    if not required.intersection(caller["groups"]):
        logger.warning(
            f"Forbidden: caller {caller['email']} (groups={caller['groups']}) "
            f"attempted operation '{operation}' requiring one of {sorted(required)}"
        )
        raise Exception(
            f"Unauthorized: operation '{operation}' requires membership in one of "
            f"{sorted(required)}"
        )


def _get_user_allowed_config_versions(caller_email, caller_sub=""):
    """The caller's ``allowedConfigVersions``, or None for unrestricted.

    Thin wrapper over the shared fail-closed lookup so every consumer of this
    rule resolves it identically. Raises ``ScopeLookupError`` when the scope
    cannot be evaluated — the caller must deny, never fall back to unrestricted.
    """
    return resolve_allowed_config_versions(
        caller_email,
        caller_sub=caller_sub,
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=_dynamodb,
        cache=_user_scope_cache,
        cache_ttl=_USER_SCOPE_CACHE_TTL,
    )


def validate_version_name(name):
    """Validate version name: alphanumeric, hyphens, underscores, periods, max 50 chars.

    Periods are allowed so semver-style names work — notably the config
    versions feature presets create (e.g. `sample-health-insurance-review-v0.1.6`,
    from apply_feature_config_preset). Periods are safe in the DynamoDB
    `Config#<name>` key and never participate in dot-path splitting (which only
    applies to config *field* paths, not version names).
    """
    if not name or not isinstance(name, str):
        return False
    # Reserved names collide with sentinel records in the configuration table
    # (e.g. the active-profile pointer), so a user must not be able to claim one.
    if name in RESERVED_VERSION_NAMES:
        return False
    # fullmatch, not match with `$`: `$` also matches before a trailing newline,
    # so "lending\n" would pass and name a different key from "lending".
    if len(name) > 50 or not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
        return False
    # A name made only of periods ("." or "..") reads as a path segment
    # wherever a profile name is joined into a path or shown as one.
    return name.strip(".") != ""


def validate_description(description):
    """Validate description: max 200 chars only"""
    if description is None or description == "":
        return True  # Optional field
    if not isinstance(description, str):
        return False
    return len(description) <= 200


def handler(event, context):
    """
    AWS Lambda handler for GraphQL operations related to configuration.

    Returns structured responses with success/error information:

    Success response:
    {
        "success": true,
        "Schema": {...},
        "Default": {...},
        "Custom": {...}
    }

    Error response:
    {
        "success": false,
        "error": {
            "type": "ValidationError" | "JSONDecodeError",
            "message": "...",
            "validationErrors": [...]  // if ValidationError
        }
    }
    """
    # `attributes` (the dry run's) and `attributeValue` (an attribute mapping's)
    # are document data, never logged (#1851).
    logger.info(
        "Event received: "
        f"{json.dumps(sanitize_event_for_logging(event, extra_deny_keys=('attributes', 'attributeValue')))}"
    )

    # Extract the GraphQL operation type
    operation = event["info"]["fieldName"]

    # Initialize ConfigurationManager
    manager = ConfigurationManager()

    # Get caller info for scope enforcement
    caller = _get_caller_info(event)
    # Defense-in-depth: enforce group membership server-side before any work.
    _enforce_operation_group(operation, caller)
    allowed_versions = None
    if not caller["is_admin"]:
        # Fails CLOSED. A scope that cannot be *evaluated* — no UsersTable wired,
        # no email claim on the verified identity, a DynamoDB query that fails —
        # is not the same as a caller with no restriction, and must not be read as
        # one (AUTH.T07). Denying here costs a non-admin caller an error on this
        # one request; the alternative silently serves every configuration profile
        # in the deployment to a caller entitled to a subset.
        try:
            allowed_versions = _get_user_allowed_config_versions(
                caller["email"], caller.get("sub", "")
            )
        except ScopeLookupError as e:
            logger.error(
                f"Denying '{operation}': config-version scope could not be "
                f"resolved: {e}"
            )
            raise PermissionError(
                "Unauthorized: your configuration scope could not be verified"
            ) from e
        logger.info(
            f"Config scope for {caller['email']}: {allowed_versions or 'unrestricted'}"
        )

    # The two routing operations answer a bad request by raising ``ValueError``,
    # which the dispatcher returns as a 400 with the message. They are dispatched
    # here because the block below turns every exception into a
    # ``{success: false}`` payload, a shape their result types do not have.
    if operation == "getReviewQueueReferences":
        return handle_get_review_queue_references(
            manager, event.get("arguments") or {}, allowed_versions
        )
    if operation == "convertRoutingDmn":
        return handle_convert_routing_dmn(event.get("arguments") or {})
    if operation == "validateRoutingCondition":
        return handle_validate_routing_condition(event.get("arguments") or {})

    try:
        if operation == "getConfigVersions":
            return handle_get_config_versions(manager, allowed_versions)
        elif operation == "getConfigVersion":
            version_name = event["arguments"].get("versionName")
            # Enforce scope on getConfigVersion
            if not scope_allows(allowed_versions, version_name):
                return {
                    "success": False,
                    "error": {
                        "type": "Unauthorized",
                        "message": f"Access denied: version '{version_name}' is not in your allowed scope",
                    },
                }
            config_result = handle_get_configuration(manager, version_name)
            # Reduced for a caller whose only entitlement is annotation. Applied here
            # rather than inside handle_get_configuration so the full payload has one
            # producer and the narrowing is visible at the authorization boundary.
            if not _FULL_CONFIG_GROUPS.intersection(caller["groups"]):
                logger.info(
                    "Reducing getConfigVersion to the class vocabulary for "
                    f"{caller['email']} (groups={caller['groups']})"
                )
                return {
                    "success": config_result.get("success", True),
                    "Schema": {},
                    "Default": _class_vocabulary_only(config_result.get("Default")),
                    "Custom": _class_vocabulary_only(config_result.get("Custom")),
                }
            return config_result
        elif operation == "updateConfiguration":
            args = event["arguments"]
            version = args.get("versionName")
            custom_config = args.get("customConfig")
            description = args.get("description")
            if not version:
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "versionId is required",
                    },
                }
            # Validate version name if provided
            if not validate_version_name(version):
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "Version name can only contain letters, numbers, hyphens, and underscores (max 50 characters)",
                    },
                }
            # Validate description if provided
            if description and not validate_description(description):
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "Description cannot exceed 200 characters",
                    },
                }
            # RBAC: scope-enforce non-admin writes. If the caller has
            # a restricted `allowedConfigVersions` scope, they MUST NOT
            # be able to update any version outside that scope, even
            # for plain updateConfiguration (without saveAsVersion).
            # The message names the caller's own scope, so an Author creating a
            # profile learns which names they may use. It is the same whether
            # or not the profile exists, so it tells them nothing about
            # profiles outside their scope.
            if not scope_allows(allowed_versions, version):
                return {
                    "success": False,
                    "error": {
                        "type": "Unauthorized",
                        "message": f"Access denied: version '{version}' is not in your allowed scope{_scope_hint(allowed_versions)}",
                    },
                }
            # RBAC: "Save as Default" is an Admin-only operation. The
            # updateConfiguration mutation allows Admin+Author at the schema level,
            # but the saveAsDefault flag requires the Admin role. Save as Profile
            # (saveAsVersion) is decided by the profile write rule below, which
            # lets an Author create a profile within their scope.
            is_save_as_version = False
            is_reset_to_default = False
            if custom_config:
                config_data = (
                    json.loads(custom_config)
                    if isinstance(custom_config, str)
                    else custom_config
                )
                is_save_as_default = (
                    config_data.get("saveAsDefault", False)
                    if isinstance(config_data, dict)
                    else False
                )
                is_save_as_version = bool(
                    config_data.get("saveAsVersion", False)
                    if isinstance(config_data, dict)
                    else False
                )
                is_reset_to_default = bool(
                    config_data.get("resetToDefault", False)
                    if isinstance(config_data, dict)
                    else False
                )
                if is_save_as_default and not caller["is_admin"]:
                    return {
                        "success": False,
                        "error": {
                            "type": "Unauthorized",
                            "message": "Access denied: 'Save as Default' is an Admin-only operation",
                        },
                    }
                # The profile a Save as copies is read to compare its routing
                # rules with the copy's, so it must be within the caller's scope
                # like any profile they read. Otherwise the comparison would tell
                # a scoped Author whether an out-of-scope profile's routing
                # matches a guess.
                copy_of = (
                    config_data.get("copyOf") if isinstance(config_data, dict) else None
                )
                if copy_of is not None and not caller["is_admin"]:
                    if not isinstance(copy_of, str) or not scope_allows(
                        allowed_versions, copy_of
                    ):
                        logger.warning(
                            "Rejecting a Save as whose copyOf source is outside "
                            "the caller's configuration scope"
                        )
                        return {
                            "success": False,
                            "error": {
                                "type": "Unauthorized",
                                "message": f"Access denied: configuration profile '{copy_of}' is not in your allowed scope",
                            },
                        }
            # Writing `default` or a stack-managed profile is Admin-only whatever
            # the request's flags say: an unflagged save reaches the same state
            # Save as Default does. A profile that does not exist yet is created by
            # the write, which an Author may do within their scope (an unscoped
            # Author any new name, a scoped Author a name one of their pattern
            # entries matches); see ConfigurationManager.profile_write_check. The
            # write is then held to the state checked: `must_exist` for an edit,
            # should the profile be deleted after this check, and `must_be_new`
            # for a create, should one be created after it.
            existed = _assert_may_write_profile(
                manager, caller, version, allowed_versions
            )
            # Save as Profile replaces the named profile's whole configuration
            # with `default` plus the request. For an Author it only creates: an
            # existing profile is edited with an ordinary save, which keeps the
            # rest of its configuration.
            if is_save_as_version and existed is True:
                logger.warning(
                    f"Rejecting a Save as Profile onto existing profile '{version}' "
                    "from a caller who is not an Admin"
                )
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": f"Configuration Profile '{version}' already exists. Choose a new name for the profile",
                    },
                }
            # What the saved configuration will not do although the save is
            # accepted; the manager adds to the list and still returns a bool.
            collected: list[str] = []
            success = manager.handle_update_custom_configuration(
                custom_config,
                version,
                description,
                created_by=caller["email"],
                # Reset to default is the escape from a bad profile, so it is not
                # held to the function-name rule (see _admin_settings_write_guard).
                write_guard=_admin_settings_write_guard(
                    caller["is_admin"], check_function_names=not is_reset_to_default
                ),
                routing_queue_lookup=_routing_queue_lookup(),
                warnings=collected,
                must_exist=existed is True,
                must_be_new=existed is False,
            )
            return {
                "success": success,
                "message": "Configuration updated successfully"
                if success
                else "Configuration update failed",
                "warnings": collected or None,
            }
        elif operation == "setActiveVersion":
            args = event["arguments"]
            version = args.get("versionName")
            # RBAC: scope-enforce. A scoped Author cannot flip the
            # active version pointer onto something outside their scope,
            # which would otherwise redirect new document processing to a
            # config they aren't trusted with.
            if not scope_allows(allowed_versions, version):
                return {
                    "success": False,
                    "error": {
                        "type": "Unauthorized",
                        "message": f"Access denied: version '{version}' is not in your allowed scope",
                    },
                }
            # The same name rule every other profile operation applies, which
            # refuses the reserved names of the table's own bookkeeping rows.
            if not validate_version_name(version):
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "versionName is required and must be a valid profile name",
                    },
                }
            return handle_set_active_version(manager, version)
        elif operation == "deleteConfigVersion":
            args = event["arguments"]
            version = args.get("versionName")
            # RBAC: scope-enforce. A scoped Author cannot delete a
            # version outside their scope. (Deletion of `default` is
            # also blocked inside handle_delete_config_version.)
            if not scope_allows(allowed_versions, version):
                return {
                    "success": False,
                    "error": {
                        "type": "Unauthorized",
                        "message": f"Access denied: version '{version}' is not in your allowed scope",
                    },
                }
            return handle_delete_config_version(manager, version)

        elif operation in (
            "listConfigProfileRevisions",
            "getConfigProfileRevision",
            "restoreConfigProfileRevision",
            "labelConfigProfileRevision",
            "deleteConfigProfileRevision",
        ):
            args = event["arguments"]
            profile = args.get("profileName")
            # Scope is enforced at the PROFILE, never at the revision: a
            # revision is content inside a profile, so one check covers every
            # revision operation and there is only one place to get it right.
            if not scope_allows(allowed_versions, profile):
                return {
                    "success": False,
                    "error": {
                        "type": "Unauthorized",
                        "message": f"Access denied: configuration profile '{profile}' is not in your allowed scope",
                    },
                }
            if not validate_version_name(profile):
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "profileName is required and must be a valid profile name",
                    },
                }
            if operation == "listConfigProfileRevisions":
                return handle_list_profile_revisions(manager, profile)
            revision = args.get("revision")
            try:
                revision = int(revision)
            except (TypeError, ValueError):
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "revision is required and must be a number",
                    },
                }
            if operation == "getConfigProfileRevision":
                return handle_get_profile_revision(manager, profile, revision)
            if operation == "restoreConfigProfileRevision":
                # A restore rewrites the profile's configuration, so it follows
                # the same rule as a save.
                _assert_may_write_profile(manager, caller, profile)
                return handle_restore_profile_revision(
                    manager,
                    profile,
                    revision,
                    caller["email"],
                    # A restore brings back a configuration the profile has already
                    # run, so it is not held to the function-name rule.
                    write_guard=_admin_settings_write_guard(
                        caller["is_admin"], check_function_names=False
                    ),
                )
            if operation == "labelConfigProfileRevision":
                # A label exempts a revision from retention, so labelling follows
                # the profile's write rule like a restore, and only an Admin may
                # clear or replace an existing label (deleting a revision is
                # Admin-only).
                _assert_may_write_profile(manager, caller, profile)
                return handle_label_profile_revision(
                    manager,
                    profile,
                    revision,
                    args.get("label"),
                    args.get("notes"),
                    may_replace_label=caller["is_admin"],
                )
            return handle_delete_profile_revision(manager, profile, revision)

        elif operation == "listConfigPrefixMappings":
            # Deliberately unfiltered — Admin-only, and a partially-filtered view of
            # a longest-prefix rule cannot be read correctly. See
            # _OPERATION_REQUIRED_GROUPS.
            return handle_list_prefix_mappings(manager)
        elif operation == "putConfigPrefixMapping":
            # Admin-only, so there is no caller scope to apply: an Admin has none.
            # The scope that matters for a mapping is enforced at UPLOAD time, on
            # the resolved profile — see upload_resolver.resolve_destination.
            return handle_put_prefix_mapping(
                manager, event["arguments"], caller["email"]
            )
        elif operation == "deleteConfigPrefixMapping":
            return handle_delete_prefix_mapping(
                manager, event["arguments"].get("prefix") or "", caller["email"]
            )
        elif operation == "listConfigAttributeMappings":
            # Admin-only and unfiltered, like the prefix mappings beside it.
            return handle_list_attribute_mappings(manager)
        elif operation == "putConfigAttributeMapping":
            # Admin-only: the scope that matters is enforced where a document is
            # routed, on the resolved profile.
            return handle_put_attribute_mapping(
                manager, event["arguments"], caller["email"]
            )
        elif operation == "deleteConfigAttributeMapping":
            return handle_delete_attribute_mapping(
                manager, event["arguments"], caller["email"]
            )
        elif operation == "listConfigPrefixMappingHistory":
            # Admin-only and unfiltered, like the list it explains.
            return handle_list_prefix_mapping_history(
                manager, event.get("arguments") or {}
            )
        elif operation == "listTenants":
            return handle_list_tenants(manager)
        elif operation == "putTenant":
            # Admin-only, so there is no caller scope to apply.
            return handle_put_tenant(manager, event["arguments"], caller["email"])
        elif operation == "deleteTenant":
            return handle_delete_tenant(
                manager, event["arguments"].get("tenantId") or ""
            )
        elif operation == "resolveConfigPrefixMapping":
            # The one prefix-mapping operation a non-Admin can call, so its answer
            # is scope-filtered rather than refused — a SCOPED Author needs to
            # know what will happen to a key without learning the names of
            # profiles outside their scope.
            return handle_resolve_prefix_mapping(
                manager, event["arguments"], allowed_versions
            )

        elif operation == "getPricing":
            return handle_get_pricing(manager)
        elif operation == "updatePricing":
            args = event["arguments"]
            pricing_config = args.get("pricingConfig")
            return handle_update_pricing(manager, pricing_config)
        elif operation == "restoreDefaultPricing":
            return handle_restore_default_pricing(manager)
        elif operation == "getModelConfigLimits":
            return handle_get_model_config_limits(manager)
        elif operation == "updateModelConfigLimits":
            args = event["arguments"]
            model_config_limits = args.get("modelConfigLimits")
            return handle_update_model_config_limits(manager, model_config_limits)
        elif operation == "restoreDefaultModelConfigLimits":
            return handle_restore_default_model_config_limits(manager)
        elif operation == "listConfigurationLibrary":
            return handle_list_config_library(event["arguments"])
        elif operation == "getConfigurationLibraryFile":
            return handle_get_config_library_file(event["arguments"])
        elif operation == "generateRuleJson":
            args = event["arguments"]
            rule_description = args.get("ruleDescription")
            if not rule_description or not rule_description.strip():
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "ruleDescription is required and cannot be empty",
                    },
                }
            if len(rule_description) > 2000:
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "ruleDescription cannot exceed 2000 characters",
                    },
                }
            return handle_generate_rule_json(manager, rule_description.strip())
        else:
            raise Exception(f"Unsupported operation: {operation}")
    except ConfigurationValidationError as e:
        # A cross-field rule checked at the write boundary. A deliberate refusal
        # reported as data, like the inert-hook refusal below.
        logger.error(f"Configuration validation refusal: {e}")
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except ConfigurationConflictError as e:
        # The profile kept changing while this save was re-applied to it, and the
        # write that would have replaced the newer configuration was refused.
        # Reloading shows the configuration that won.
        logger.warning(f"Configuration save refused, concurrent change: {e}")
        return {
            "success": False,
            "error": {"type": "Conflict", "message": str(e)},
        }
    except RevisionNotRecordedError as e:
        # A deliberate refusal (#1778): the profile has revision history and this
        # save's revision could not be recorded, so it was refused or undone
        # rather than leave the profile different from what its documents run.
        # The message says which, and that is what the admin acts on; the generic
        # handler below would frame it as a product bug.
        logger.error(f"Configuration save refused, revision not recorded: {e}")
        return {
            "success": False,
            "error": {"type": "RevisionNotRecorded", "message": str(e)},
        }
    except InertGatingHookError as e:
        # A deliberate refusal, not a fault: the configuration registers an
        # `onError: fail` pipeline hook at a point its processing mode can never
        # reach, so the gate could not work (#982). Reported as a ValidationError
        # with the message verbatim — falling through to the generic handler below
        # would label it "UnexpectedError", which reads to an admin as a product bug
        # rather than as the specific thing they have to change. It is a ValueError
        # subclass, and so a SIBLING of json.JSONDecodeError rather than a parent or
        # child of it, so neither clause can shadow the other whatever the order.
        logger.error(f"Pipeline-hook reachability refusal: {e}")
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except ValidationError as e:
        # Pydantic validation error - return structured error for UI
        logger.error(f"Configuration validation error: {e}")

        # Build structured error response that UI can parse
        validation_errors = []
        for error in e.errors():
            field_path = " -> ".join(str(loc) for loc in error["loc"])
            validation_errors.append(
                {"field": field_path, "message": error["msg"], "type": error["type"]}
            )

        # Return error as data (not exception) so UI can handle it
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": "Configuration validation failed",
                "validationErrors": validation_errors,
            },
        }

    except json.JSONDecodeError as e:
        # JSON parsing error - return structured error
        logger.error(f"JSON decode error: {e}")
        return {
            "success": False,
            "error": {
                "type": "JSONDecodeError",
                "message": f"Invalid JSON format: {str(e)}",
                "position": {
                    "line": e.lineno if hasattr(e, "lineno") else None,
                    "column": e.colno if hasattr(e, "colno") else None,
                },
            },
        }
    except PermissionError:
        # An authorization refusal must reach the dispatcher as 403, not become a
        # 200 "UnexpectedError" payload.
        raise
    except Exception as e:
        # Catch all other exceptions to prevent lambda failures
        logger.error(f"Unexpected error in {operation}: {str(e)}", exc_info=True)
        error_text = caller_error_text(
            e, operation=str(operation), context=context, event=event
        )
        return {
            "success": False,
            "error": {
                "type": "UnexpectedError",
                "message": f"An unexpected error occurred: {error_text}",
            },
        }


def handle_get_review_queue_references(manager, args, allowed_versions):
    """One page of the routing rules that send documents to a review queue.

    The page covers a number of profiles, not a number of references, so it can
    be empty and still have a ``nextToken``.
    """
    queue_id = args.get("queueId")
    if not isinstance(queue_id, str) or not queue_id.strip():
        raise ValueError("BAD_ARGUMENT: queueId is required")
    limit = args.get("limit")
    if limit is None:
        limit = DEFAULT_PROFILES_PER_PAGE
    elif isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("BAD_ARGUMENT: limit must be a positive integer")
    cursor = args.get("nextToken")
    if cursor is not None and not isinstance(cursor, str):
        raise ValueError("BAD_ARGUMENT: nextToken must be a string")
    references, next_cursor = find_queue_references(
        manager,
        queue_id.strip().lower(),
        limit=limit,
        cursor=cursor or None,
        allowed_versions=allowed_versions,
    )
    return {
        "items": [
            {
                "profile": reference.profile,
                "revision": reference.revision,
                "published": reference.published,
                "ruleId": reference.rule_id,
                "ruleLabel": reference.rule_label or None,
                "reviewRoutingEnabled": reference.review_routing_enabled,
            }
            for reference in references
        ],
        "nextToken": next_cursor,
    }


def handle_convert_routing_dmn(args):
    """Convert a routing section to DMN XML, or DMN XML to a routing section.

    ``to_dmn`` takes the routing section as JSON text and returns ``xml``;
    ``from_dmn`` takes DMN XML and returns ``routing`` as JSON text. Nothing is
    read or saved: an imported table reaches a profile only when the caller
    saves it, and is validated then. Input the conversion cannot take is refused
    with a message that names what is wrong.
    """
    direction = args.get("direction")
    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("BAD_ARGUMENT: content is required")
    size = len(content.encode("utf-8"))
    if size > MAX_DMN_BYTES:
        raise ValueError(
            f"TOO_LARGE: the content is {size} bytes; the limit is "
            f"{MAX_DMN_BYTES} bytes"
        )
    if direction == _TO_DMN:
        try:
            routing = RoutingConfig.model_validate(json.loads(content))
        except ValidationError as e:
            raise ValueError(
                f"INVALID_ROUTING: the content is not a routing section "
                f"({e.error_count()} problem(s), the first at "
                f"{'.'.join(str(part) for part in e.errors()[0]['loc']) or 'the top'})"
            ) from None
        except ValueError:
            raise ValueError("INVALID_ROUTING: the content is not valid JSON") from None
        try:
            xml = routing_dmn.export_xml(
                routing, dmn_version=args.get("dmnVersion") or "1.5"
            )
        except DecisionTableError as e:
            raise ValueError(f"INVALID_ROUTING: {e}") from None
        return {"xml": xml, "routing": None}
    if direction == _FROM_DMN:
        try:
            routing = routing_dmn.import_xml(content)
        except DecisionTableError as e:
            raise ValueError(f"INVALID_DMN: {e}") from None
        return {"routing": json.dumps(routing.model_dump()), "xml": None}
    raise ValueError(f"BAD_ARGUMENT: direction must be '{_TO_DMN}' or '{_FROM_DMN}'")


def _json_argument(args, name):
    """An AWSJSON argument as ``(value, size in bytes)``; ``(None, 0)`` when absent."""
    raw = args.get(name)
    if raw is None or raw == "":
        return None, 0
    text = raw if isinstance(raw, str) else json.dumps(raw)
    size = len(text.encode("utf-8"))
    if not isinstance(raw, str):
        return raw, size
    try:
        return json.loads(raw), size
    except ValueError:
        raise ValueError(f"BAD_ARGUMENT: {name} is not valid JSON") from None


def _size_checked(args, name, limit, what):
    value, size = _json_argument(args, name)
    if size > limit:
        raise ValueError(
            f"TOO_LARGE: {what} is {size} bytes; the limit is {limit} bytes"
        )
    return value, size


def handle_validate_routing_condition(args):
    """Check one routing condition as Save checks it (``check_routing_condition``).

    ``condition`` is the condition as JSON; ``classes`` and ``policyClasses`` are
    the editor's unsaved lists, so the answer is the one Save gives for the same
    table. An invalid condition is an answer, ``{valid: false, message, column}``,
    not an error; input that is not a condition is ``BAD_ARGUMENT`` and input over
    the bounds is ``TOO_LARGE`` (both a 400). Nothing is read or saved.
    """
    condition, _ = _size_checked(
        args, "condition", MAX_CONDITION_CHECK_BYTES, "the condition"
    )
    if not isinstance(condition, dict):
        raise ValueError("BAD_ARGUMENT: condition must be a JSON object")
    classes, classes_size = _json_argument(args, "classes")
    policy_classes, policy_size = _json_argument(args, "policyClasses")
    if classes_size + policy_size > MAX_CONDITION_CLASSES_BYTES:
        raise ValueError(
            f"TOO_LARGE: the classes and policy classes are "
            f"{classes_size + policy_size} bytes; the limit is "
            f"{MAX_CONDITION_CLASSES_BYTES} bytes"
        )
    for name, value in (("classes", classes), ("policyClasses", policy_classes)):
        if value is not None and not isinstance(value, list):
            raise ValueError(f"BAD_ARGUMENT: {name} must be a JSON list")
    for name in ("tableId", "ruleId"):
        if args.get(name) is not None and not isinstance(args.get(name), str):
            raise ValueError(f"BAD_ARGUMENT: {name} must be a string")
    try:
        parsed = RoutingCondition.model_validate(condition)
    except ValidationError as e:
        raise ValueError(
            f"BAD_ARGUMENT: the condition is not a routing condition "
            f"({e.error_count()} problem(s), the first at "
            f"{'.'.join(str(part) for part in e.errors()[0]['loc']) or 'the top'})"
        ) from None
    # check_routing_condition reads only these two attributes.
    config = SimpleNamespace(classes=classes or [], policy_classes=policy_classes or [])
    try:
        check_routing_condition(
            config,
            parsed,
            table_id=args.get("tableId") or DEFAULT_TABLE_ID,
            rule_id=args.get("ruleId") or "",
        )
    except ConfigurationValidationError as e:
        return {
            "valid": False,
            "message": str(e),
            "column": getattr(e, "column", None),
        }
    return {"valid": True, "message": None, "column": None}


def _policy_rule_findings(default_cfg, custom_cfg) -> dict:
    """The policy rules of the effective configuration that may hold values from
    one document (``policyRuleFindings``).

    The effective list is the version's ``policy_classes`` when it sets the key,
    otherwise Default's. A failure of the check is reported as ``CHECK_FAILED``
    rather than as no findings, so the Policy Schema tab never shows a silent pass.
    """
    try:
        custom = custom_cfg if isinstance(custom_cfg, dict) else {}
        default = default_cfg if isinstance(default_cfg, dict) else {}
        classes = (
            custom.get("policy_classes")
            if "policy_classes" in custom
            else default.get("policy_classes")
        )
        findings = find_document_specific_rules(
            classes if isinstance(classes, list) else []
        )
        return {"findings": [f.to_dict() for f in findings], "error": None}
    except Exception:  # noqa: BLE001 — reported in the response, never fatal
        # No rule text in the log: a rule may quote a document's values.
        logger.warning("policy rule check failed", exc_info=True)
        return {"findings": [], "error": "CHECK_FAILED"}


def handle_get_configuration(manager, version: str):
    """
    Handle the getConfiguration GraphQL query
    Returns Schema and version configuration items.

    DESIGN PATTERN (CRITICAL):
    - Default: Full stack baseline (Pydantic validated)
    - Version: SPARSE DELTAS ONLY (raw from DynamoDB, NO Pydantic defaults!)
    - Frontend merges Default + Version for display
    - Runtime uses get_merged_configuration() for processing

    This design allows:
    - Stack upgrades to safely update Default without losing user customizations
    - Empty Version = all defaults (clean reset)
    - User customizations survive stack updates

    ANTI-PATTERNS TO AVOID:
    - DO NOT auto-copy default → version when version is empty
    - DO NOT use Pydantic validation on version (fills in defaults)
    """
    try:
        # Get Schema configuration (Pydantic validated - this is correct for Schema)
        schema_config = manager.get_configuration(CONFIG_TYPE_SCHEMA)
        if schema_config:
            # Remove config_type discriminator before sending to frontend
            schema_dict = schema_config.model_dump(
                mode="python", exclude={"config_type"}
            )
        else:
            schema_dict = {}
        # The editor shows these settings read-only to a caller who is not an
        # Admin; the marks come from the definition the write guard enforces.
        schema_dict = mark_admin_only_schema(schema_dict)

        # Get Default configuration (Pydantic validated - full stack baseline)
        default_config = manager.get_configuration(CONFIG_TYPE_CONFIG, DEFAULT_VERSION)
        if default_config and isinstance(default_config, IDPConfig):
            default_dict = default_config.model_dump(
                mode="python", exclude={"config_type"}
            )
        else:
            default_dict = {}

        if not version:
            raise ValueError("version is missing")

        # Get Version configuration as RAW dict (NO Pydantic defaults!)
        # This is critical for the sparse delta pattern to work correctly
        version_dict = manager.get_raw_configuration(CONFIG_TYPE_CONFIG, version)

        # If version dict doesn't exist or is empty, return empty dict
        # DO NOT auto-copy Default → Custom (this breaks the delta pattern)
        if not version_dict:
            logger.info(
                "Custom config is empty or not found - returning empty dict (expected behavior)"
            )
            version_dict = {}
        elif version != "default":
            # `model_routing.require_lambda_hook` is not inherited from Default
            # (#2611): the runtime merge reads a profile without it as not
            # hook-only, so the page must show it that way too, or it would
            # restrict a profile the server treats as unrestricted and a save
            # would leave the setting off without saying so.
            from idp_common.config.hook_only import with_own_model_routing

            with_own_model_routing(version_dict)

        # Return all configurations as dicts (GraphQL requires JSON-serializable)
        result = {
            "success": True,
            "Schema": schema_dict,
            "Default": default_dict,
            "Custom": {} if version == "default" else version_dict,
        }
        result["policyRuleFindings"] = json.dumps(
            _policy_rule_findings(result["Default"], result["Custom"])
        )

        logger.info("Returning configuration (default=full, Version=deltas only)")
        return result

    except Exception as e:
        logger.error(f"Error in getConfiguration: {str(e)}")
        raise e


#: Presets every stack already deploys as stack-managed profiles, so the library
#: does not offer them for import as well. The preset stays in the library's
#: bucket: it is the stack's default ConfigurationPreset and the source the
#: managed copies are generated from (scripts/generate_lending_managed_configs.py).
PRESETS_DEPLOYED_AS_MANAGED_PROFILES = {
    "unified": {
        "lending-package-sample": (
            "lending-package-pipeline",
            "lending-package-bda",
            "lending-package-textract-insights",
        ),
    },
}


def handle_list_config_library(args):
    """
    List available configurations from S3 config_library for a specific pattern
    Returns: { success: bool, items: [...], error: str }
    """
    import boto3
    from botocore.exceptions import ClientError

    pattern = args.get("pattern")
    if not pattern:
        return {"success": False, "items": [], "error": "Pattern parameter is required"}

    try:
        s3_client = boto3.client("s3")
        bucket_name = os.environ.get("CONFIGURATION_BUCKET")
        prefix = f"config_library/{pattern}/"

        logger.info(
            f"Listing config library for pattern: {pattern} in bucket: {bucket_name}"
        )

        # List "directories" under the pattern folder
        response = s3_client.list_objects_v2(
            Bucket=bucket_name, Prefix=prefix, Delimiter="/"
        )

        items = []

        # CommonPrefixes are the "directories" (config folders)
        for common_prefix in response.get("CommonPrefixes", []):
            config_dir = common_prefix["Prefix"]
            config_name = config_dir.rstrip("/").split("/")[-1]
            if config_name in PRESETS_DEPLOYED_AS_MANAGED_PROFILES.get(pattern, {}):
                continue

            # Check if README.md exists in this config directory
            readme_key = f"{config_dir}README.md"
            has_readme = False

            try:
                s3_client.head_object(Bucket=bucket_name, Key=readme_key)
                has_readme = True
            except ClientError as e:
                if e.response["Error"]["Code"] != "404":
                    logger.warning(f"Error checking README for {config_name}: {e}")

            # Detect which config file type exists (prefer YAML, fallback to JSON)
            config_file_type = None
            yaml_key = f"{config_dir}config.yaml"
            json_key = f"{config_dir}config.json"

            try:
                s3_client.head_object(Bucket=bucket_name, Key=yaml_key)
                config_file_type = "yaml"
            except ClientError:
                # YAML doesn't exist, try JSON
                try:
                    s3_client.head_object(Bucket=bucket_name, Key=json_key)
                    config_file_type = "json"
                except ClientError:
                    logger.warning(
                        f"No config file found for {config_name} (checked yaml and json)"
                    )
                    # Skip this config if no config file exists
                    continue

            items.append(
                {
                    "name": config_name,
                    "hasReadme": has_readme,
                    "path": config_dir,
                    "configFileType": config_file_type,
                }
            )

        if not items:
            logger.info(f"No configurations found for pattern: {pattern}")

        logger.info(f"Found {len(items)} configurations for pattern: {pattern}")
        return {"success": True, "items": items, "error": None}

    except ClientError as e:
        logger.error(f"S3 error listing config library: {e}")
        error_text = caller_error_text(e, operation="handle_list_config_library")
        return {
            "success": False,
            "items": [],
            "error": f"Failed to list configurations: {error_text}",
        }
    except Exception as e:
        logger.error(f"Error listing config library: {e}")
        error_text = caller_error_text(e, operation="handle_list_config_library")
        return {
            "success": False,
            "items": [],
            "error": f"Unexpected error: {error_text}",
        }


def handle_get_config_library_file(args):
    """
    Get a specific file (config.yaml or README.md) from config library
    Returns: { success: bool, content: str, contentType: str, error: str }
    """
    import boto3
    from botocore.exceptions import ClientError

    pattern = args.get("pattern")
    config_name = args.get("configName")
    file_name = args.get("fileName")

    if not all([pattern, config_name, file_name]):
        return {
            "success": False,
            "content": "",
            "contentType": "",
            "error": "Missing required parameters",
        }

    # Security: Only allow specific file names
    if file_name not in ["config.yaml", "config.json", "README.md"]:
        return {
            "success": False,
            "content": "",
            "contentType": "",
            "error": f"Invalid file name: {file_name}",
        }

    try:
        s3_client = boto3.client("s3")
        bucket_name = os.environ.get("CONFIGURATION_BUCKET")
        key = f"config_library/{pattern}/{config_name}/{file_name}"

        logger.info(f"Getting file from S3: {bucket_name}/{key}")

        response = s3_client.get_object(Bucket=bucket_name, Key=key)
        content = response["Body"].read().decode("utf-8")

        # Set appropriate content type based on file extension
        if file_name == "README.md":
            content_type = "text/markdown"
        elif file_name == "config.json":
            content_type = "application/json"
        else:
            content_type = "text/yaml"

        logger.info(
            f"Successfully retrieved {file_name} for {pattern}/{config_name} "
            f"({len(content)} bytes)"
        )
        return {
            "success": True,
            "content": content,
            "contentType": content_type,
            "error": None,
        }

    except ClientError as e:
        if e.response["Error"]["Code"] == "NoSuchKey":
            error_msg = f"File not found: {file_name}"
        else:
            error_msg = f"S3 error: {caller_error_text(e, operation='handle_get_config_library_file')}"

        logger.error(f"Error getting config library file: {error_msg}")
        return {
            "success": False,
            "content": "",
            "contentType": "",
            "error": error_msg,
        }
    except Exception as e:
        logger.error(f"Error getting config library file: {e}")
        error_text = caller_error_text(e, operation="handle_get_config_library_file")
        return {
            "success": False,
            "content": "",
            "contentType": "",
            "error": f"Unexpected error: {error_text}",
        }


def _non_chargeable_units(pricing_dict):
    """Per pricing entry, the units the backend declares non-chargeable.

    The web UI prices the document cost table in the browser and cannot import
    ``idp_common.metering_units``, so without this it had to decide for itself
    what a pricing entry omitting a unit means — and it answered $0.00 for every
    such unit, including the ones the reporting table records as an explicit NULL
    because nobody has priced them (issue #1406). Carrying the declarations in the
    response makes the panel a reader of this deployment's own answer rather than
    a second implementation of the rule.

    The expansion is :func:`idp_common.metering_units.declared_free_units`, which
    is the single place the two registers and their differing scopes are known.
    Nothing is decided here: this walks the entries of the pricing payload being
    returned and asks that function about each one, so a key a user added to their
    own pricing configuration is covered on the same terms as a shipped one.

    Entries with nothing declared are left out rather than carried as an empty
    list, so the payload names only the keys that have an answer.
    """
    answers = {}
    for entry in pricing_dict.get("pricing") or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        units = declared_free_units(name)
        if units:
            answers[name] = list(units)
    return answers


def handle_get_pricing(manager):
    """
    Handle the getPricing GraphQL query
    Returns both merged pricing and default pricing for UI diff/restore features

    This mirrors the Default/Custom pattern for IDP configuration:
    - DefaultPricing: Full baseline from deployment (stored at deployment time)
    - CustomPricing: The table the Pricing page saved; laid over DefaultPricing per
      model and unit
    - Returns:
      - pricing: Merged result (default + custom overrides)
      - defaultPricing: Original defaults for diff highlighting and restore
      - nonChargeableUnits: Per pricing key, which units a declaration in
        ``idp_common.metering_units`` makes free — so the UI's cost table renders
        a unit that is merely unpriced as unpriced, instead of as $0.00. See
        :func:`_non_chargeable_units`.

    Returns: { success: bool, pricing: {...}, defaultPricing: {...},
               nonChargeableUnits: {...}, error: {...} }
    """
    try:
        # Effective pricing: DefaultPricing with CustomPricing laid over it per row
        pricing_config = manager.get_merged_pricing()

        # Also get default pricing for UI diff/restore features
        default_pricing_config = manager.get_configuration(CONFIG_TYPE_DEFAULT_PRICING)

        empty_pricing = {
            "textract": {},
            "bedrock": {},
            "bda": {},
            "sagemaker": {},
        }

        if pricing_config and isinstance(pricing_config, PricingConfig):
            # Convert to dict, excluding config_type discriminator
            pricing_dict = pricing_config.model_dump(
                mode="python", exclude={"config_type"}
            )
            logger.info("Returning merged pricing configuration from DynamoDB")
        else:
            # No DefaultPricing in DynamoDB - this shouldn't happen after deployment
            logger.warning("No DefaultPricing found in DynamoDB")
            pricing_dict = empty_pricing

        if default_pricing_config and isinstance(default_pricing_config, PricingConfig):
            default_pricing_dict = default_pricing_config.model_dump(
                mode="python", exclude={"config_type"}
            )
            logger.info("Returning default pricing for UI diff/restore")
        else:
            logger.warning("No DefaultPricing found for diff/restore")
            default_pricing_dict = empty_pricing

        return {
            "success": True,
            "pricing": pricing_dict,
            "defaultPricing": default_pricing_dict,
            # Derived from the pricing payload above, so a user-added key is
            # covered too. Keyed by pricing key because the declarations are
            # scoped two ways and the consumer must not have to know which.
            "nonChargeableUnits": _non_chargeable_units(pricing_dict),
        }

    except Exception as e:
        logger.error(f"Error in getPricing: {str(e)}")
        error_text = caller_error_text(e, operation="handle_get_pricing")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to get pricing: {error_text}",
            },
        }


def handle_update_pricing(manager, pricing_config_json):
    """
    Handle the updatePricing GraphQL mutation
    Saves the submitted pricing table to DynamoDB as CustomPricing

    The UI sends the whole table. When reading, its rows are laid over
    DefaultPricing per model and unit (see ConfigurationManager.get_merged_pricing).

    Args:
        manager: ConfigurationManager instance
        pricing_config_json: JSON string or dict with the pricing table

    Returns: { success: bool, message: str, error: {...} }
    """
    try:
        # Parse JSON if it's a string
        if isinstance(pricing_config_json, str):
            pricing_data = json.loads(pricing_config_json)
        else:
            pricing_data = pricing_config_json

        # Validate and create PricingConfig
        pricing_config = PricingConfig(**pricing_data)

        # Save to CustomPricing (the full table)
        success = manager.save_custom_pricing(pricing_config)

        if success:
            logger.info("Custom pricing configuration updated successfully")
            return {
                "success": True,
                "message": "Pricing configuration updated successfully",
            }
        else:
            return {
                "success": False,
                "message": "Failed to save pricing configuration",
                "error": {
                    "type": "SaveError",
                    "message": "Failed to save pricing configuration to database",
                },
            }

    except ValidationError as e:
        logger.error(f"Pricing validation error: {e}")
        validation_errors = []
        for error in e.errors():
            field_path = " -> ".join(str(loc) for loc in error["loc"])
            validation_errors.append(
                {"field": field_path, "message": error["msg"], "type": error["type"]}
            )
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": "Pricing validation failed",
                "validationErrors": validation_errors,
            },
        }

    except json.JSONDecodeError as e:
        logger.error(f"JSON decode error in pricing: {e}")
        return {
            "success": False,
            "error": {
                "type": "JSONDecodeError",
                "message": f"Invalid JSON format: {str(e)}",
            },
        }

    except Exception as e:
        logger.error(f"Error in updatePricing: {str(e)}")
        error_text = caller_error_text(e, operation="handle_update_pricing")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to update pricing: {error_text}",
            },
        }


def handle_restore_default_pricing(manager):
    """
    Handle the restoreDefaultPricing GraphQL mutation
    Restores pricing to the default values by deleting CustomPricing

    This simply deletes the CustomPricing record from DynamoDB.
    After deletion, get_merged_pricing() returns DefaultPricing only.

    Returns: { success: bool, message: str, error: {...} }
    """
    try:
        # Delete CustomPricing - this effectively resets to defaults
        success = manager.delete_custom_pricing()

        if success:
            logger.info("Pricing restored to default by deleting CustomPricing")
            return {
                "success": True,
                "message": "Pricing restored to default values",
            }
        else:
            return {
                "success": False,
                "message": "Failed to restore default pricing",
                "error": {
                    "type": "DeleteError",
                    "message": "Failed to delete custom pricing from database",
                },
            }

    except Exception as e:
        logger.error(f"Error in restoreDefaultPricing: {str(e)}")
        error_text = caller_error_text(e, operation="handle_restore_default_pricing")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to restore default pricing: {error_text}",
            },
        }


def handle_get_model_config_limits(manager):
    """
    Handle the getModelConfigLimits GraphQL query
    Returns both effective and default model limits for UI diff/restore features

    Mirrors the DefaultPricing/CustomPricing pattern, except Custom stores the
    FULL replacement list (model_limits is ordered, first-match-wins):
    - DefaultModelConfigLimits: baseline seeded from config_library/model_config_limits.yaml
    - CustomModelConfigLimits: complete user-edited replacement list
    - Returns:
      - modelConfigLimits: Effective result (Custom if present, else Default)
      - defaultModelConfigLimits: Original defaults for diff highlighting and restore

    Returns: { success: bool, modelConfigLimits: {...}, defaultModelConfigLimits: {...}, error: {...} }
    """
    try:
        limits_config = manager.get_merged_model_config_limits()

        # Also get defaults for UI diff/restore features
        default_limits_config = manager.get_configuration(
            CONFIG_TYPE_DEFAULT_MODEL_CONFIG_LIMITS
        )

        empty_limits = {"model_limits": []}

        if limits_config and isinstance(limits_config, ModelConfigLimitsConfig):
            limits_dict = limits_config.model_dump(
                mode="python", exclude={"config_type"}, exclude_none=True
            )
            logger.info("Returning effective model config limits from DynamoDB")
        else:
            # No DefaultModelConfigLimits in DynamoDB - stack predates the seed
            logger.warning("No DefaultModelConfigLimits found in DynamoDB")
            limits_dict = empty_limits

        if default_limits_config and isinstance(
            default_limits_config, ModelConfigLimitsConfig
        ):
            default_limits_dict = default_limits_config.model_dump(
                mode="python", exclude={"config_type"}, exclude_none=True
            )
            logger.info("Returning default model config limits for UI diff/restore")
        else:
            logger.warning("No DefaultModelConfigLimits found for diff/restore")
            default_limits_dict = empty_limits

        return {
            "success": True,
            "modelConfigLimits": limits_dict,
            "defaultModelConfigLimits": default_limits_dict,
        }

    except Exception as e:
        logger.error(f"Error in getModelConfigLimits: {str(e)}")
        error_text = caller_error_text(e, operation="handle_get_model_config_limits")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to get model config limits: {error_text}",
            },
        }


def handle_update_model_config_limits(manager, model_config_limits_json):
    """
    Handle the updateModelConfigLimits GraphQL mutation
    Saves the complete user-edited limits list to CustomModelConfigLimits

    The payload must be the FULL ordered list —
    model_limits is matched first-pattern-wins, so order is semantic.

    Args:
        manager: ConfigurationManager instance
        model_config_limits_json: JSON string or dict with the full model_limits list

    Returns: { success: bool, message: str, error: {...} }
    """
    try:
        # Parse JSON if it's a string
        if isinstance(model_config_limits_json, str):
            limits_data = json.loads(model_config_limits_json)
        else:
            limits_data = model_config_limits_json

        # Validate and create ModelConfigLimitsConfig
        limits_config = ModelConfigLimitsConfig(**limits_data)

        # Save to CustomModelConfigLimits (full replacement list)
        success = manager.save_custom_model_config_limits(limits_config)

        if success:
            logger.info("Custom model config limits updated successfully")
            return {
                "success": True,
                "message": (
                    "Model config limits updated successfully. Running workers "
                    "pick up the change within about a minute."
                ),
            }
        else:
            return {
                "success": False,
                "message": "Failed to save model config limits",
                "error": {
                    "type": "SaveError",
                    "message": "Failed to save model config limits to database",
                },
            }

    except ValidationError as e:
        logger.error(f"Model config limits validation error: {e}")
        validation_errors = []
        for error in e.errors():
            field_path = " -> ".join(str(loc) for loc in error["loc"])
            validation_errors.append(
                {"field": field_path, "message": error["msg"], "type": error["type"]}
            )
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": "Model config limits validation failed",
                "validationErrors": validation_errors,
            },
        }

    except json.JSONDecodeError as e:
        logger.error(f"JSON decode error in model config limits: {e}")
        return {
            "success": False,
            "error": {
                "type": "JSONDecodeError",
                "message": f"Invalid JSON format: {str(e)}",
            },
        }

    except Exception as e:
        logger.error(f"Error in updateModelConfigLimits: {str(e)}")
        error_text = caller_error_text(e, operation="handle_update_model_config_limits")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to update model config limits: {error_text}",
            },
        }


def handle_restore_default_model_config_limits(manager):
    """
    Handle the restoreDefaultModelConfigLimits GraphQL mutation
    Restores limits to defaults by deleting CustomModelConfigLimits

    After deletion, get_merged_model_config_limits() returns
    DefaultModelConfigLimits only.

    Returns: { success: bool, message: str, error: {...} }
    """
    try:
        success = manager.delete_custom_model_config_limits()

        if success:
            logger.info(
                "Model config limits restored to default by deleting CustomModelConfigLimits"
            )
            return {
                "success": True,
                "message": "Model config limits restored to default values",
            }
        else:
            return {
                "success": False,
                "message": "Failed to restore default model config limits",
                "error": {
                    "type": "DeleteError",
                    "message": "Failed to delete custom model config limits from database",
                },
            }

    except Exception as e:
        logger.error(f"Error in restoreDefaultModelConfigLimits: {str(e)}")
        error_text = caller_error_text(
            e, operation="handle_restore_default_model_config_limits"
        )
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to restore default model config limits: {error_text}",
            },
        }


def handle_get_config_versions(manager, allowed_versions=None):
    """
    Handle the getConfigVersions GraphQL query
    Returns list of all available configuration versions, filtered by user scope.
    """
    try:
        versions = manager.list_config_versions()

        # Filter by user's allowed config versions if scope is set
        if allowed_versions:
            versions = [
                v
                for v in versions
                if scope_allows(allowed_versions, v.get("versionName"))
            ]
            logger.info(
                f"Filtered config versions by scope: {len(versions)} versions returned"
            )

        return {"success": True, "versions": versions}

    except Exception as e:
        logger.error(f"Error in getConfigVersions: {str(e)}")
        error_text = caller_error_text(e, operation="handle_get_config_versions")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to get configuration versions: {error_text}",
            },
        }


# ===== Configuration Profile revisions =====
#
# A revision is an immutable numbered snapshot of one profile's configuration,
# cut on every save. All five operations below are already scope-checked at the
# profile in handler(); they must not re-derive access from anything else.


def handle_list_profile_revisions(manager, profile):
    """Revision history for one Configuration Profile, newest first."""
    try:
        revisions = manager.list_revisions(profile)
        # Whether the configuration the editor shows is the revision new documents
        # run. Advisory: a failure to work it out must not hide the history.
        try:
            matches = manager.head_matches_published(profile)
        except Exception as e:  # noqa: BLE001
            logger.warning(
                f"Could not compare '{profile}' with its published revision: {e}"
            )
            matches = None
        return {
            "success": True,
            "revisions": revisions,
            "profileMatchesPublished": matches,
        }
    except Exception as e:
        logger.error(f"Error listing revisions for '{profile}': {e}")
        error_text = caller_error_text(e, operation="handle_list_profile_revisions")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to list revisions: {error_text}",
            },
        }


def handle_get_profile_revision(manager, profile, revision):
    """
    Full configuration recorded in one revision.

    Returned as a JSON string so the UI can feed it straight into the same
    comparison view it uses for profiles.

    The conversion to the current config format is **the manager's**, in
    `ConfigurationManager._read_revision_body` — that is the one authoritative
    statement of where a revision changes shape, and it covers every consumer
    rather than this view alone. The call below is defence in depth: it is
    idempotent and returns the body unchanged for one already converted, and it
    keeps this layer's own guarantee testable. The stored body is not rewritten,
    and restore is unchanged.
    """
    try:
        config = manager.get_revision(profile, revision)
        if config is None:
            return {
                "success": False,
                "error": {
                    "type": "NotFound",
                    "message": f"Revision r{revision} of '{profile}' is no longer retained",
                },
            }
        config = migrate_config(copy.deepcopy(config))
        return {"success": True, "config": json.dumps(config, default=str)}
    except Exception as e:
        logger.error(f"Error reading r{revision} of '{profile}': {e}")
        error_text = caller_error_text(e, operation="handle_get_profile_revision")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to read revision: {error_text}",
            },
        }


def handle_restore_profile_revision(
    manager, profile, revision, caller_email, write_guard=None
):
    """
    Restore an earlier revision as the profile's current configuration.

    Restoring is a forward-only operation: the restored configuration is saved as
    a NEW revision, so the state being replaced stays inspectable. ``write_guard``
    (see ``idp_common.config.configuration_manager.WriteGuard``) may refuse it.
    """
    try:
        new_revision = manager.restore_revision(
            profile, revision, created_by=caller_email, write_guard=write_guard
        )
        return {
            "success": True,
            "revision": new_revision,
            "message": f"Restored r{revision} as r{new_revision}",
        }
    except PermissionError:
        raise
    except ConfigurationConflictError as e:
        return {
            "success": False,
            "error": {"type": "Conflict", "message": str(e)},
        }
    except RevisionNotRecordedError as e:
        # Same refusal, same type as the save path (#1778).
        return {
            "success": False,
            "error": {"type": "RevisionNotRecorded", "message": str(e)},
        }
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except Exception as e:
        logger.error(f"Error restoring r{revision} of '{profile}': {e}")
        error_text = caller_error_text(e, operation="handle_restore_profile_revision")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to restore revision: {error_text}",
            },
        }


def handle_label_profile_revision(
    manager, profile, revision, label, notes, may_replace_label=True
):
    """Label a revision, which also exempts it from retention pruning.

    ``may_replace_label`` is False for a caller who is not an Admin; see
    ``ConfigurationManager.label_revision``.
    """
    if label is not None and not validate_description(label):
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": "Label cannot exceed 200 characters",
            },
        }
    if notes is not None and not validate_description(notes):
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": "Notes cannot exceed 200 characters",
            },
        }
    try:
        try:
            updated = manager.label_revision(
                profile,
                revision,
                label=label,
                notes=notes,
                may_replace_label=may_replace_label,
            )
        except PermissionError as refused:
            logger.warning(
                f"Rejecting a label change on r{revision} of '{profile}': {refused}"
            )
            raise PermissionError(f"ROLE: {refused}") from None
        if not updated:
            return {
                "success": False,
                "error": {
                    "type": "NotFound",
                    "message": f"Revision r{revision} of '{profile}' was not found",
                },
            }
        return {"success": True, "message": f"Updated r{revision}"}
    except PermissionError:
        raise
    except Exception as e:
        logger.error(f"Error labeling r{revision} of '{profile}': {e}")
        error_text = caller_error_text(e, operation="handle_label_profile_revision")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to label revision: {error_text}",
            },
        }


def handle_delete_profile_revision(manager, profile, revision):
    """Delete one revision. Admin-only (enforced in _OPERATION_REQUIRED_GROUPS)."""
    try:
        deleted = manager.delete_revision(profile, revision)
        if not deleted:
            return {
                "success": False,
                "error": {
                    "type": "NotFound",
                    "message": f"Revision r{revision} of '{profile}' was not found",
                },
            }
        return {"success": True, "message": f"Deleted r{revision}"}
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except Exception as e:
        logger.error(f"Error deleting r{revision} of '{profile}': {e}")
        error_text = caller_error_text(e, operation="handle_delete_profile_revision")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to delete revision: {error_text}",
            },
        }


# ---------------------------------------------------------------------------
# Configuration prefix mappings
# ---------------------------------------------------------------------------


def _profile_head_exists(manager, profile):
    """Whether a profile head item is there, without reading its configuration body.

    ``ProjectionExpression`` matters: the body is tens to hundreds of KB gzipped
    into the same item.
    """
    item = manager.table.get_item(
        Key={"Configuration": f"Config#{profile}"},
        ProjectionExpression="Configuration",
    ).get("Item")
    return bool(item)


def _prefix_mapping_store(manager):
    return PrefixMappingStore(manager.table)


def handle_list_prefix_mappings(manager):
    """Every config prefix mapping, most-specific-first.

    The order is the order resolution evaluates, so the admin table reads as the
    decision procedure rather than as an unordered list.
    """
    try:
        return {"success": True, "mappings": _prefix_mapping_store(manager).list()}
    except Exception as e:
        logger.error(f"Error listing configuration prefix mappings: {e}")
        error_text = caller_error_text(e, operation="handle_list_prefix_mappings")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to list mappings: {error_text}",
            },
        }


def handle_put_prefix_mapping(manager, args, actor):
    """Create or replace one mapping, refusing one that could never resolve.

    Validating the profile and revision here rather than at ingest matters: a
    mapping naming something that does not exist reads as configured and silently
    does nothing, and the operator who would notice is not the one who wrote it.
    """
    prefix = args.get("prefix") or ""
    profile = args.get("configProfile") or ""
    revision = args.get("configRevision")
    precedence = args.get("metadataPrecedence") or DEFAULT_PRECEDENCE

    rejection = prefix_rejection_reason(prefix) or description_rejection_reason(
        args.get("description")
    )
    if rejection:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": rejection},
        }
    if not validate_version_name(profile):
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": "configProfile is required and must be a valid profile name",
            },
        }
    if precedence not in PRECEDENCE_VALUES:
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": (
                    f"metadataPrecedence must be one of {', '.join(PRECEDENCE_VALUES)}"
                ),
            },
        }

    try:
        # A mapping that would move a tenant's documents into another tenant's
        # profiles -- or place documents from outside a tenant into its view -- is
        # refused here, at the one place a mapping is written. Read inside the try:
        # an unreadable tenant index refuses the write rather than skipping the
        # check, because a mapping saved unchecked is exactly the crossing this
        # check exists to stop.
        boundary = mapping_rejection_reason(
            prefix, profile, _tenant_store(manager).list()
        )
        if boundary:
            return {
                "success": False,
                "error": {"type": "ValidationError", "message": boundary},
            }
        if not _profile_head_exists(manager, profile):
            return {
                "success": False,
                "error": {
                    "type": "NotFound",
                    "message": f"Configuration Profile '{profile}' does not exist",
                },
            }

        if revision is not None:
            try:
                revision = int(revision)
            except (TypeError, ValueError):
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": "configRevision must be a number, or omitted to "
                        "follow the profile's published revision",
                    },
                }
            if manager.get_revision(profile, revision) is None:
                return {
                    "success": False,
                    "error": {
                        "type": "NotFound",
                        "message": (
                            f"Revision r{revision} of '{profile}' is not retained, "
                            f"so a mapping cannot pin it"
                        ),
                    },
                }
        entry = _prefix_mapping_store(manager).put(
            prefix,
            profile,
            config_revision=revision,
            metadata_precedence=precedence,
            # An explicit `enabled: null` must not read as disabled -- absent and
            # null both mean "not specified", and the default is enabled.
            enabled=bool(True if args.get("enabled") is None else args["enabled"]),
            description=args.get("description"),
            actor=actor,
        )

        # Pin AFTER the mapping exists, not before. Retention keeps the published
        # revision, labelled revisions and test-run-pinned revisions, and nothing
        # else, so a revision-pinned mapping is a FOURTH referent `prune()` does not
        # know about and the body would eventually be deleted under a mapping that
        # still names it. But `PrefixMappingStore.delete` deliberately never unpins
        # (a test run may have pinned the same revision and nothing records which
        # referent asked), so a pin taken before a put that then fails --
        # PrefixMappingConflict, MAX_MAPPINGS, a validation refusal -- is a
        # permanent pin with no mapping referencing it and nothing that can ever
        # release it. Pinning second makes the only failure the recoverable one.
        if revision is not None and not manager.mark_revision_pinned(profile, revision):
            return {
                "success": False,
                # A DISTINCT error type, and the written entry alongside it, because
                # this is the one `success: false` on this operation where the
                # mapping does exist. A caller that cannot tell it apart from a
                # validation refusal shows a warning over a table that has no such
                # row, which reads as "nothing was saved" -- the opposite of what
                # the message says and of what the admin has to act on.
                "mapping": entry,
                "error": {
                    "type": "PartialSuccess",
                    "message": (
                        f"The mapping for '{prefix}' was saved, but r{revision} of "
                        f"'{profile}' could not be protected from retention, so it "
                        f"may be pruned. Label that revision, or re-save the "
                        f"mapping to retry."
                    ),
                },
            }
        return {"success": True, "mapping": entry}
    except PrefixMappingConflict as e:
        return {"success": False, "error": {"type": "Conflict", "message": str(e)}}
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except Exception as e:
        logger.error(f"Error saving configuration prefix mapping {prefix!r}: {e}")
        error_text = caller_error_text(e, operation="handle_put_prefix_mapping")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to save mapping: {error_text}",
            },
        }


def handle_delete_prefix_mapping(manager, prefix, actor=None):
    """Remove one mapping.

    Deliberately does not unpin a revision the mapping pinned — a test run may have
    pinned the same one and nothing records which referent set the flag. See
    PrefixMappingStore.delete.
    """
    try:
        if not _prefix_mapping_store(manager).delete(prefix, actor=actor):
            return {
                "success": False,
                "error": {
                    "type": "NotFound",
                    "message": f"No configuration prefix mapping for '{prefix}'",
                },
            }
        return {"success": True, "message": f"Deleted mapping for '{prefix}'"}
    except PrefixMappingConflict as e:
        return {"success": False, "error": {"type": "Conflict", "message": str(e)}}
    except Exception as e:
        logger.error(f"Error deleting configuration prefix mapping {prefix!r}: {e}")
        error_text = caller_error_text(e, operation="handle_delete_prefix_mapping")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to delete mapping: {error_text}",
            },
        }


def _optional_positive_int(args, name, *, ceiling=None):
    """``args[name]`` as a positive int, ``None`` when absent, else ``ValueError``."""
    value = args.get(name)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive whole number")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive whole number") from None
    if number < 1 or (ceiling is not None and number > ceiling):
        bound = f" no greater than {ceiling}" if ceiling is not None else ""
        raise ValueError(f"{name} must be a positive whole number{bound}")
    return number


# ---------------------------------------------------------------------------
# Configuration attribute mappings (#1851): beside the prefix mappings, Admin-only
# like them. See idp_common.config.attribute_mappings for how they are weighed.
# ---------------------------------------------------------------------------


def _attribute_value_argument(raw):
    """The mapping's value from its ``AWSJSON`` argument: a JSON string, number or
    boolean (``"\"bordereau\""``, ``42``, ``true``)."""
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(
                "attributeValue must be a JSON string, number or boolean"
            ) from None
    return raw


def handle_list_attribute_mappings(manager):
    try:
        return {
            "success": True,
            "mappings": AttributeMappingStore(manager.table).list(),
        }
    except Exception as e:
        logger.error(f"Error listing configuration attribute mappings: {e}")
        error_text = caller_error_text(e, operation="handle_list_attribute_mappings")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to list mappings: {error_text}",
            },
        }


def handle_put_attribute_mapping(manager, args, actor):
    """Create or replace one attribute mapping, refusing one that could not resolve.

    An attribute mapping follows its profile's published revision; it does not pin
    one, so there is no revision to retain or to refuse a revision delete over.
    """
    attribute_key = args.get("attributeKey") or ""
    profile = args.get("configProfile") or ""
    try:
        value = _attribute_value_argument(args.get("attributeValue"))
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    rejection = attribute_mapping_rejection_reason(
        attribute_key, value
    ) or description_rejection_reason(args.get("description"))
    if rejection:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": rejection},
        }
    if not validate_version_name(profile):
        return {
            "success": False,
            "error": {
                "type": "ValidationError",
                "message": "configProfile is required and must be a valid profile name",
            },
        }
    try:
        if not _profile_head_exists(manager, profile):
            return {
                "success": False,
                "error": {
                    "type": "NotFound",
                    "message": f"Configuration Profile '{profile}' does not exist",
                },
            }
        entry = AttributeMappingStore(manager.table).put(
            attribute_key,
            value,
            profile,
            enabled=bool(True if args.get("enabled") is None else args["enabled"]),
            description=args.get("description"),
            actor=actor,
        )
        return {"success": True, "mapping": entry}
    except PrefixMappingConflict as e:
        return {"success": False, "error": {"type": "Conflict", "message": str(e)}}
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except Exception as e:
        # Names the key, never the value: the value is document data.
        logger.error(
            f"Error saving the configuration attribute mapping on {attribute_key!r}: "
            f"{type(e).__name__}"
        )
        error_text = caller_error_text(e, operation="handle_put_attribute_mapping")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to save mapping: {error_text}",
            },
        }


def handle_delete_attribute_mapping(manager, args, actor):
    attribute_key = args.get("attributeKey") or ""
    try:
        value = _attribute_value_argument(args.get("attributeValue"))
        rejection = attribute_mapping_rejection_reason(attribute_key, value)
        if rejection:
            return {
                "success": False,
                "error": {"type": "ValidationError", "message": rejection},
            }
        if not AttributeMappingStore(manager.table).delete(
            attribute_key, value, actor=actor
        ):
            return {
                "success": False,
                "error": {
                    "type": "NotFound",
                    "message": (
                        f"No configuration attribute mapping for that value of "
                        f"'{attribute_key}'"
                    ),
                },
            }
        return {"success": True, "message": f"Deleted a mapping on '{attribute_key}'"}
    except PrefixMappingConflict as e:
        return {"success": False, "error": {"type": "Conflict", "message": str(e)}}
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except Exception as e:
        logger.error(
            f"Error deleting a configuration attribute mapping on {attribute_key!r}: "
            f"{type(e).__name__}"
        )
        error_text = caller_error_text(e, operation="handle_delete_attribute_mapping")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to delete mapping: {error_text}",
            },
        }


def handle_list_prefix_mapping_history(manager, args):
    """The append-only change log for config prefix mappings, newest first.

    ``prefix`` narrows it to one mapping's changes, including after that mapping
    was deleted. ``before`` is the cursor a previous page returned as
    ``nextBefore``. See ``PrefixMappingStore.history``.
    """
    try:
        limit = _optional_positive_int(args, "limit", ceiling=MAX_HISTORY_PAGE)
        before = _optional_positive_int(args, "before")
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    prefix = args.get("prefix")
    if prefix is not None and not isinstance(prefix, str):
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": "prefix must be a string"},
        }
    try:
        page = _prefix_mapping_store(manager).history(
            prefix or None, limit=limit or DEFAULT_HISTORY_PAGE, before=before
        )
        return {
            "success": True,
            "entries": page["entries"],
            "nextBefore": page["nextBefore"],
        }
    except Exception as e:
        logger.error(f"Error reading the configuration prefix mapping history: {e}")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": "Failed to read the mapping history",
            },
        }


def _tenant_store(manager):
    return TenantStore(manager.table)


def handle_list_tenants(manager):
    """Every tenant declaration, plus this stack's isolation mode and grant source."""
    try:
        return {
            "success": True,
            "tenants": _tenant_store(manager).list(),
            "isolationMode": "Strict" if is_strict_isolation() else "Off",
            "grantSource": tenant_grant_source(),
        }
    except Exception as e:
        logger.error(f"Error listing tenants: {e}")
        error_text = caller_error_text(e, operation="handle_list_tenants")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to list tenants: {error_text}",
            },
        }


def handle_put_tenant(manager, args, actor):
    """Create or replace one tenant declaration.

    Refused when it is malformed, overlaps another tenant, would put an EXISTING
    prefix mapping across the new boundary, or would leave an EXISTING user scope
    reaching more than one tenant. The mapping check runs inside the store's
    read-modify-write (``validate_against``) against the tenant set as it would be
    after this write, so it judges the same snapshot the write is conditioned on.
    The user scopes are read once, before it: they are not in the item the write
    is conditioned on, so re-reading them per attempt would buy nothing. Either
    read failing raises, and so refuses the write.
    """
    tenant_id = args.get("tenantId") or ""
    prefixes = args.get("prefixes") or []
    if isinstance(prefixes, str):
        prefixes = [prefixes]
    pattern = args.get("profilePattern") or ""
    granted_by = args.get("grantedBy") or []
    if isinstance(granted_by, str):
        granted_by = [granted_by]
    mapping_store = _prefix_mapping_store(manager)
    try:
        users_table_name = os.environ.get("USERS_TABLE_NAME", "")
        if not users_table_name:
            raise RuntimeError(
                "USERS_TABLE_NAME is not set, so existing user scopes cannot be "
                "checked against the tenant set"
            )
        scopes = stored_scopes(_dynamodb.Table(users_table_name))
        entry = _tenant_store(manager).put(
            tenant_id,
            list(prefixes),
            pattern,
            description=args.get("description"),
            granted_by=list(granted_by),
            actor=actor,
            validate_against=lambda tenants: (
                mappings_rejection_reason(mapping_store.list(), tenants)
                or stored_scopes_rejection_reason(scopes, tenants)
            ),
        )
        return {"success": True, "tenant": entry}
    except TenantConflict as e:
        return {"success": False, "error": {"type": "Conflict", "message": str(e)}}
    except ValueError as e:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": str(e)},
        }
    except Exception as e:
        logger.error(f"Error saving tenant {tenant_id!r}: {e}")
        error_text = caller_error_text(e, operation="handle_put_tenant")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to save tenant: {error_text}",
            },
        }


def handle_delete_tenant(manager, tenant_id):
    """Remove one tenant declaration.

    Leaves its prefix mappings and profiles in place: deleting the declaration
    removes the boundary checks for that tenant, not the tenant's data.
    """
    try:
        if not _tenant_store(manager).delete(tenant_id):
            return {
                "success": False,
                "error": {"type": "NotFound", "message": f"No tenant '{tenant_id}'"},
            }
        return {"success": True, "message": f"Deleted tenant '{tenant_id}'"}
    except TenantConflict as e:
        return {"success": False, "error": {"type": "Conflict", "message": str(e)}}
    except Exception as e:
        logger.error(f"Error deleting tenant {tenant_id!r}: {e}")
        error_text = caller_error_text(e, operation="handle_delete_tenant")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to delete tenant: {error_text}",
            },
        }


def _dry_run_attributes(raw):
    """``(attributes, None)`` or ``(None, message)`` for the dry run's argument.

    ``attributes`` is ``AWSJSON``: a JSON-encoded object, or the decoded one.
    """
    if raw is None or raw == "" or raw == {}:
        return {}, None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None, "attributes must be a JSON object of key to value"
    try:
        return validate_attributes(raw), None
    except AttributeValidationError as e:
        return None, str(e)


def handle_resolve_prefix_mapping(manager, args, allowed_config_versions):
    """Dry run: what configuration would an object at this key process under?

    Two things this answer is careful about.

    **It is scope-filtered.** A caller outside the resolved profile's scope is told
    that the destination is out of their scope and is NOT told the profile's name.
    Returning the name would make this a profile-name enumeration oracle for every
    scoped caller, which is the thing ``getConfigVersions`` is scope-filtered to
    prevent.

    **It is labelled mapping-only.** There is no object yet, so this cannot read the
    real ``config-version`` metadata; the caller passes what it intends to send. An
    answer presented as final would disagree with reality for every upload that
    carries metadata the caller did not declare here.
    """
    key = args.get("objectKey") or ""
    if not key:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": "objectKey is required"},
        }
    # The attributes the upload will carry (#1851), validated by the shared rules,
    # so the dry run applies the attribute mappings ingest will apply.
    attributes, attribute_error = _dry_run_attributes(args.get("attributes"))
    if attribute_error:
        return {
            "success": False,
            "error": {"type": "ValidationError", "message": attribute_error},
        }
    try:
        mappings = _prefix_mapping_store(manager).list()
        attribute_mappings = (
            AttributeMappingStore(manager.table).list() if attributes else []
        )
        assignment = resolve_config_assignment(
            key,
            metadata_profile=args.get("metadataProfile"),
            metadata_revision=args.get("metadataRevision"),
            mappings=mappings,
            attributes=attributes,
            attribute_mappings=attribute_mappings,
            active_profile=manager.resolve_active_version,
            published_revision=manager.resolve_published_revision,
            # Supplied so this call site injects the same seams as the ingest path
            # and the upload resolver; a dry run that answers a different question
            # from the one ingest will answer is worse than no dry run.
            profile_exists=lambda profile: _profile_head_exists(manager, profile),
        )
    except Exception as e:
        logger.error(f"Error resolving the configuration for {key!r}: {e}")
        error_text = caller_error_text(e, operation="handle_resolve_prefix_mapping")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to resolve a configuration: {error_text}",
            },
        }

    # The scope check is applied HERE rather than delegated to
    # resolve_config_assignment's own `allowed_profiles`. Same matcher
    # (`scope_allows`, the one every consumer shares), but local — so the
    # enforcement is visible in this file, which is what makes it verifiable by
    # scan_api_rbac's S4 check rather than merely asserted in the expectations entry.
    #
    # ⚠️ The subject is every profile this answer could DISCLOSE, not the one it
    # selected. Two outcomes name a profile while `assignment.profile` is something
    # else: a rejection has no profile at all, and metadata precedence resolves to
    # the caller's own (in-scope by construction) while explaining that it beat the
    # mapping's. Checking only `assignment.profile` leaves both of those naming an
    # out-of-scope profile in `reason`, one probe at a time — the oracle
    # `getConfigVersions` is scope-filtered to prevent.
    #
    # ⚠️ The DECLARED profile is in the subject set too, and for a different reason
    # from the other two: it is the caller's own input, so including it discloses
    # nothing. It is here so this answer matches the one the upload will get.
    # `resolve_config_assignment` refuses a declared out-of-scope profile even where
    # a mapping overrides it -- the override does not stop it being stamped on the
    # object, and it becomes live if the mapping read fails open at ingest -- so
    # omitting it here would have the dry run approve a destination the upload then
    # 403s, which is the one failure mode a dry run must not have.
    matched = find_match(key, mappings)
    # And every profile an attribute mapping would claim for these attributes, for
    # the reason the declared profile is here.
    claimed = (
        []
        if args.get("metadataProfile")
        else [
            m["configProfile"]
            for m in find_attribute_matches(attributes, attribute_mappings)
        ]
    )
    subjects = [
        p
        for p in (
            assignment.profile,
            matched["configProfile"] if matched else None,
            args.get("metadataProfile"),
            *claimed,
        )
        if p
    ]
    if any(not scope_allows(allowed_config_versions, p) for p in subjects):
        return {
            "success": True,
            "assignment": {
                "objectKey": key,
                "outOfScope": True,
                # Nothing describing a profile survives, including the prefix: the
                # caller supplied a KEY, so returning the mapping that governs it
                # tells them where the boundary sits and walks out the routing
                # policy a probe at a time. They still learn the actionable part.
                "mappingPrefix": None,
                "reason": (
                    "That destination is governed by a Configuration Profile "
                    "outside your allowed configuration scope."
                ),
                "configProfile": None,
                "configRevision": None,
                "source": None,
                "conflict": None,
                "rejected": None,
            },
        }
    # Strict isolation refuses at ingest a document whose key and profile belong to
    # different tenants, so the dry run reports the same refusal before the upload.
    # The upload panel passes no `submission-source`, and nor can a browser upload.
    # The reason is deliberately generic: the specific one names the tenant that owns
    # this key, which a scoped caller probing keys is not entitled to learn.
    if is_strict_isolation() and not assignment.rejected:
        try:
            tenants = TenantStore(manager.table).list()
        except Exception as e:
            logger.error(f"Error reading tenants for the dry run of {key!r}: {e}")
            return {
                "success": False,
                "error": {
                    "type": "Error",
                    "message": "Failed to read the tenant declarations",
                },
            }
        if ingest_rejection_reason(key, assignment.profile, tenants):
            return {
                "success": True,
                "assignment": {
                    "objectKey": key,
                    "outOfScope": False,
                    "configProfile": assignment.profile,
                    "configRevision": assignment.revision,
                    "source": "rejected",
                    "mappingPrefix": assignment.mapping_prefix,
                    "conflict": assignment.conflict,
                    "rejected": True,
                    "reason": (
                        "Refused under strict tenant isolation: this destination "
                        "and the profile it would be processed under do not belong "
                        "to the same tenant."
                    ),
                },
            }
    return {
        "success": True,
        "assignment": {
            "objectKey": key,
            "outOfScope": False,
            "configProfile": assignment.profile,
            "configRevision": assignment.revision,
            "source": assignment.source,
            "mappingPrefix": assignment.mapping_prefix,
            "conflict": assignment.conflict,
            "rejected": assignment.rejected,
            "reason": assignment.reason,
        },
    }


def handle_set_active_version(manager, version):
    """
    Handle the setActiveVersion GraphQL mutation
    Sets a specific version as active and deactivates others.

    BDA Auto-Sync: If the version has use_aws_blueprints=True and a linked BDA project,
    auto-syncs the config to BDA on activation to ensure it's current.
    If use_aws_blueprints=True but no BDA project exists, auto-creates one.
    """
    try:
        if not version:
            return {
                "success": False,
                "error": {
                    "type": "ValidationError",
                    "message": "versionId is required",
                },
            }

        # Check if the version exists
        config = manager.get_configuration("Config", version)
        if not config:
            return {
                "success": False,
                "error": {
                    "type": "NotFoundError",
                    "message": f"Configuration version '{version}' not found",
                },
            }

        # Set the version as active
        manager.activate_version(version)

        # BDA Auto-Sync on activation: if use_bda is enabled, ensure BDA project is synced
        bda_message = ""
        try:
            config_dict = (
                config.model_dump(mode="python")
                if hasattr(config, "model_dump")
                else {}
            )
            use_bda = flag_is_true(blueprint_mode_value(config_dict))

            if use_bda:
                bda_arn = manager.get_bda_project_arn(version)
                if bda_arn:
                    # Has linked project — log for visibility
                    logger.info(
                        f"Version {version} activated with BDA project {bda_arn}"
                    )
                    bda_message = f" BDA project linked: {bda_arn}"
                else:
                    # No BDA project — note this for the user
                    logger.info(
                        f"Version {version} activated with use_aws_blueprints=True but no BDA project linked"
                    )
                    bda_message = " Note: BDA is enabled but no project is linked. Use 'Sync to BDA' to create one."
        except Exception as bda_e:
            logger.warning(
                f"BDA check during activation failed (non-blocking): {bda_e}"
            )

        return {
            "success": True,
            "message": f"Configuration version {version} set as active.{bda_message}",
        }

    except Exception as e:
        logger.error(f"Error in setActiveVersion: {str(e)}")
        error_text = caller_error_text(e, operation="handle_set_active_version")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to set active version: {error_text}",
            },
        }


def _cleanup_linked_bda_project(manager, version):
    """Delete the profile's linked BDA project if the profile owns it.

    Returns the sentence the delete response appends: what happened to the
    linked project, or "" when there is none. A project the profile does not own
    (see ``ConfigurationManager.bda_project_owned_by``), or whose ownership
    cannot be read, is left in place. A delete that fails is reported as a
    warning, never as deleted.
    """
    try:
        bda_arn = manager.get_bda_project_arn(version, raise_errors=True)
    except Exception as e:  # noqa: BLE001 - the profile delete still proceeds
        logger.warning(f"Error checking BDA project for version {version}: {e}")
        return (
            " Warning: could not read whether a BDA project is linked to this "
            "profile, so none was deleted."
        )
    if not bda_arn:
        return ""
    try:
        owned = manager.bda_project_owned_by(version, bda_arn)
    except Exception as e:  # noqa: BLE001 - fail closed: keep the project
        logger.warning(
            f"Could not confirm that BDA project {bda_arn} belongs to profile "
            f"'{version}', so it was left in place: {e}"
        )
        owned = False
    if not owned:
        logger.info(
            f"Leaving linked BDA project {bda_arn} in place: profile '{version}' "
            f"did not create it, or another profile links it"
        )
        return (
            f" Linked BDA project left in place, because it was not created for "
            f"this profile or another profile links it: {bda_arn}"
        )
    logger.info(f"Attempting to delete linked BDA project: {bda_arn}")
    try:
        from idp_common.blueprints.service import BlueprintService

        bda_service = BlueprintService(dataAutomationProjectArn=bda_arn)
        deleted = bda_service.delete_project(bda_arn)
    except Exception as e:  # noqa: BLE001 - reported as a warning below
        logger.warning(f"Failed to delete BDA project {bda_arn}: {e}")
        deleted = False
    if not deleted:
        return f" Warning: Failed to delete linked BDA project: {bda_arn}"
    logger.info(f"Successfully deleted BDA project: {bda_arn}")
    return f" Linked BDA project deleted: {bda_arn}"


def handle_delete_config_version(manager, version, delete_bda_project=True):
    """
    Handle the deleteConfigVersion GraphQL mutation.
    Deletes a specific configuration version and optionally its linked BDA project.

    Args:
        manager: ConfigurationManager instance
        version: Version name to delete
        delete_bda_project: If True, also delete the linked BDA project (default: True)
    """
    try:
        if not version:
            return {
                "success": False,
                "error": {
                    "type": "ValidationError",
                    "message": "versionId is required",
                },
            }

        # Prevent deletion of system default version
        if version == "default":
            return {
                "success": False,
                "error": {
                    "type": "ValidationError",
                    "message": "Cannot delete system default version",
                },
            }

        # Prevent deletion of stack-managed versions
        try:
            existing_config = manager.get_configuration("Config", version)
            if existing_config and getattr(existing_config, "managed", False):
                return {
                    "success": False,
                    "error": {
                        "type": "ValidationError",
                        "message": f"Cannot delete stack-managed version '{version}'",
                    },
                }
        except Exception as e:
            logger.warning(f"Error checking managed status for version {version}: {e}")

        # Refuse while a config prefix mapping still names this profile. Deleting it
        # anyway drops every revision body (ConfigRevisionStore.delete_profile does
        # not spare a pinned one), leaving a mapping that is still listed as
        # configured and resolves to nothing: every document arriving at that prefix
        # would then silently process under the default configuration, and a
        # reprocess would stamp the phantom name onto the tracking row. Refusing is
        # better than cascading, because a mapping is an operator's routing decision
        # and deleting it on their behalf is not this operation's job to infer.
        try:
            naming = [
                entry["prefix"]
                for entry in _prefix_mapping_store(manager).list()
                if entry["configProfile"] == version
            ] + [
                # Attribute mappings (#1851) are refused on the same grounds. Named
                # by key only: the value is document data.
                f"attribute {entry['attributeKey']!r}"
                for entry in AttributeMappingStore(manager.table).list()
                if entry["configProfile"] == version
            ]
        except Exception as e:  # noqa: BLE001
            # Fail CLOSED here, unlike the ingest path: this is an irreversible admin
            # delete, so "cannot tell whether a mapping depends on it" must not read
            # as "nothing does".
            logger.error(
                f"Could not read the configuration prefix or attribute mappings "
                f"while deleting '{version}': {e}"
            )
            return {
                "success": False,
                "error": {
                    "type": "Error",
                    "message": (
                        "Could not confirm whether a configuration prefix or "
                        "attribute mapping depends on this profile, so it was not "
                        "deleted. Retry."
                    ),
                },
            }
        if naming:
            return {
                "success": False,
                "error": {
                    "type": "ValidationError",
                    "message": (
                        f"Cannot delete profile '{version}': it is assigned by "
                        f"{len(naming)} configuration mapping(s) "
                        f"({', '.join(sorted(naming))}). Delete or repoint them first "
                        "on the Prefix Mappings page, which lists both kinds."
                    ),
                },
            }

        # A linked BDA project is deleted with the profile only when this
        # deployment created it for this profile and no other profile links it.
        # BdaProjectArn alone can name any project in the account and Region
        # (syncBdaIdp links an explicit ARN), so a project that is merely linked
        # is unlinked with the profile and left in place.
        bda_cleanup_message = ""
        if delete_bda_project:
            bda_cleanup_message = _cleanup_linked_bda_project(manager, version)

        # Delete the version
        manager.delete_configuration("Config", version)

        return {
            "success": True,
            "message": f"Configuration version {version} deleted successfully.{bda_cleanup_message}",
        }

    except Exception as e:
        logger.error(f"Error in deleteConfigVersion: {str(e)}")
        error_text = caller_error_text(e, operation="handle_delete_config_version")
        return {
            "success": False,
            "error": {
                "type": "Error",
                "message": f"Failed to delete configuration version: {error_text}",
            },
        }


class RuleProfileUnavailableError(Exception):
    """The active profile, which chooses generateRuleJson's model, is unreadable."""


def _rule_translator_for_active_profile(manager):
    """A RuleTranslator using the active profile's rule-translation model and hook.

    The prompts and the value-extraction settings are the packaged
    ``translator_config.yaml``, as before. ``model_id`` and
    ``model_lambda_hook_arn`` come from the active profile's
    ``rule_validation.z3_rule_translator`` block when it has one; a profile
    without that block keeps the packaged model, which is what the request
    generated with before the profile was read.

    Raises:
        RuleProfileUnavailableError: When the active profile cannot be resolved
            or read. The caller turns that into an error result and calls no
            model: guessing a model here would send the rule to Bedrock in a
            deployment whose profile routes every model call through a hook.
    """
    import dataclasses

    from idp_common.rule_validation.z3.rule_translator import RuleTranslator

    try:
        version = manager.resolve_active_version(raise_errors=True)
        profile = manager.get_merged_configuration(version)
    except Exception as e:  # noqa: BLE001
        raise RuleProfileUnavailableError(
            f"the active configuration profile could not be read: "
            f"{caller_error_text(e, operation='handle_generate_rule_json')}"
        ) from e
    if profile is None:
        raise RuleProfileUnavailableError(
            f"the active configuration profile '{version}' was not found"
        )

    # Reuse the packaged configuration across requests in this container.
    global _rule_translator  # noqa: PLW0603
    if _rule_translator is None:
        _rule_translator = RuleTranslator()
    base = _rule_translator

    translator_config = base.translator_config
    section = profile.rule_validation.z3_rule_translator
    if section is not None:
        translator_config = dataclasses.replace(
            translator_config,
            model_id=section.model or translator_config.model_id,
            model_lambda_hook_arn=section.model_lambda_hook_arn or None,
        )
    return RuleTranslator(
        translator_config=translator_config,
        extraction_config=base.extraction_config,
    )


def handle_generate_rule_json(manager, rule_description: str):
    """
    Handle the generateRuleJson GraphQL mutation.

    Calls the Z3 RuleTranslator to convert a natural language rule description
    into a structured RuleJSON object (SMT-LIB constraints, typed parameters).
    The model, and the LambdaHook when the model is ``LambdaHook``, come from the
    active profile's ``rule_validation.z3_rule_translator`` (see
    ``_rule_translator_for_active_profile``); the request carries only the rule.

    The generated RuleJSON is returned to the UI for review and is then stored
    inline in the config under x-aws-idp-rule-json by the frontend when the
    user saves.

    Note on metering: This is a config-authoring operation (not per-document
    processing), so Bedrock token usage is logged but not merged into
    document.metering. Per-document Z3 calls (fact extraction + value
    extraction) go through idp_common.bedrock and ARE metered.

    Args:
        manager: ConfigurationManager used to read the active profile
        rule_description: Natural language rule text (e.g., "coverage_amount
            divided by annual_income must be less than or equal to 20")

    Returns:
        {success: True, ruleJson: "{...}"} on success
        {success: False, error: {...}} on failure, including an unreadable active
        profile, in which case no model is called
    """
    try:
        translator = _rule_translator_for_active_profile(manager)
    except RuleProfileUnavailableError as e:
        logger.error(f"generateRuleJson refused: {e}")
        return {
            "success": False,
            "error": {
                "type": "ConfigurationError",
                "message": f"Cannot generate RuleJSON: {e}",
            },
        }
    except Exception as e:
        logger.error(f"Error preparing the rule translator: {str(e)}", exc_info=True)
        error_text = caller_error_text(e, operation="handle_generate_rule_json")
        return {
            "success": False,
            "error": {
                "type": "TranslationError",
                "message": f"Failed to generate RuleJSON: {error_text}",
            },
        }

    try:
        logger.info(f"Generating RuleJSON for rule: '{rule_description[:80]}...'")

        # Translate the natural language rule to RuleJSON.
        # Pass empty data_example since we don't have sample data at config time.
        # This produces a Workflow B rule (no path_mappings, LLM extraction at runtime).
        rule_json = translator.translate_rule(
            natural_language_rule=rule_description,
            data_example={},
            extract_paths=False,
        )

        # Convert to dict for JSON serialization
        rule_json_dict = rule_json.to_dict()

        logger.info(
            f"Successfully generated RuleJSON with "
            f"{len(rule_json_dict.get('parameters', []))} parameters and "
            f"{len(rule_json_dict.get('constraints', []))} constraints"
        )

        return {
            "success": True,
            "ruleJson": json.dumps(rule_json_dict),
        }

    except Exception as e:
        logger.error(f"Error generating RuleJSON: {str(e)}", exc_info=True)
        error_text = caller_error_text(e, operation="handle_generate_rule_json")
        return {
            "success": False,
            "error": {
                "type": "TranslationError",
                "message": f"Failed to generate RuleJSON: {error_text}",
            },
        }
