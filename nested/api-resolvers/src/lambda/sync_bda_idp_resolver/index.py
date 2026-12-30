# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

import logging
import os
import re
from typing import Any, Dict, Optional

import boto3
from idp_common.blueprints.service import (
    EMPTY_BLUEPRINT_WARNING,
    BlueprintService,  # type: ignore[import-untyped]
    classes_not_sent,
    missing_profile_refusal,
)
from idp_common.api_adapter import caller_safe_error_message
from idp_common.blueprints.backend import (
    BACKEND_BDA,
    backend_for_project_arn,
    configured_backend_for_version,
    service_label,
)
from idp_common.config import ConfigurationManager
from idp_common.config_scope import (
    ScopeLookupError,
    caller_email_from_claims,
    caller_sub_from_claims,
    resolve_allowed_config_versions,
    scope_allows,
)
from idp_common.cognito_groups import groups_from_claim

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))
logging.getLogger("idp_common.bedrock.client").setLevel(
    os.environ.get("BEDROCK_LOG_LEVEL", os.environ.get("LOG_LEVEL", "INFO"))
)


# ----- Caller-scope enforcement for multi-user deployments ---------------
# When a customer deploys this stack with multiple Cognito users and
# restricts authors via `allowedConfigVersions` stored in the
# UsersTable (EmailIndex), syncBdaIdp MUST NOT let those authors
# mutate BDA projects tied to versions outside their scope. This
# mirrors the same check now performed in configuration_resolver.
_dynamodb = boto3.resource("dynamodb")
_user_scope_cache: dict = {}
_USER_SCOPE_CACHE_TTL = 60  # seconds

# How many orphaned blueprint ARNs to name in the response message. The rest are
# counted and left to the log line, which carries all of them.
ORPHAN_ARNS_IN_MESSAGE = 10


def _get_caller_info(event: Dict[str, Any]) -> Dict[str, Any]:
    """The caller's identity from the resolver event.

    ``email`` is the config-version scope lookup key and comes from the ``email``
    claim alone — see ``caller_email_from_claims``. ``username`` keeps its
    fallback chain: it is not a scope key.
    """
    identity = event.get("identity") or {}
    claims = identity.get("claims") or {}
    groups = groups_from_claim(claims.get("cognito:groups"))
    username = claims.get("cognito:username") or claims.get("sub") or ""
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
    }


def _get_user_allowed_config_versions(caller_email: str, caller_sub: str = ""):
    """The caller's `allowedConfigVersions`, or None for an unrestricted caller.

    Thin wrapper over the shared fail-closed lookup so every consumer of this
    rule resolves it identically. Raises `ScopeLookupError` when the scope cannot
    be evaluated; the caller must deny rather than proceed unrestricted.
    """
    return resolve_allowed_config_versions(
        caller_email,
        caller_sub=caller_sub,
        users_table_name=os.environ.get("USERS_TABLE_NAME", ""),
        dynamodb=_dynamodb,
        cache=_user_scope_cache,
        cache_ttl=_USER_SCOPE_CACHE_TTL,
    )


_BDA_PROJECT_ARN_RE = re.compile(
    r"^arn:(?P<partition>aws[a-z-]*):(?:bedrock:(?P<region>[a-z0-9-]+):"
    r"(?P<account>\d{12}):data-automation-project/[A-Za-z0-9_-]{1,128}"
    # A Textract Insights project (blueprint_service: textract-insights).
    r"|textract:(?P<tregion>[a-z0-9-]+):(?P<taccount>\d{12}):project/[A-Za-z0-9-]{12,36})$"
)


class BdaProjectArnRefused(ValueError):
    """A caller-supplied ``bdaProjectArn`` this deployment does not accept."""


def _require_own_bda_project_arn(arn: Any, context: Any) -> None:
    """Accept only a BDA project ARN in this function's partition, account and Region.

    The ARN is passed to ``GetDataAutomationProject`` and friends as given, so
    without this an ARN naming another account or an AWS-managed project reached
    the service, whose refusal named this function's role. The function's own ARN
    is the authority for partition and account; ``AWS_REGION`` for the Region.
    """
    match = _BDA_PROJECT_ARN_RE.match(arn) if isinstance(arn, str) else None
    if match is None:
        raise BdaProjectArnRefused(
            "bdaProjectArn must be a Bedrock Data Automation or Textract Insights project ARN"
        )
    own: Optional[list] = None
    function_arn = getattr(context, "invoked_function_arn", None)
    if isinstance(function_arn, str) and function_arn.count(":") >= 6:
        own = function_arn.split(":")
    expected = {
        "partition": own[1] if own else None,
        "account": own[4] if own else None,
        "region": os.environ.get("AWS_REGION") or (own[3] if own else None),
    }
    textract = match.group("tregion") is not None
    for part, value in expected.items():
        group = (
            {"region": "tregion", "account": "taccount"}.get(part, part)
            if textract
            else part
        )
        if value is not None and match.group(group) != value:
            logger.warning(
                "Rejected bdaProjectArn: its %s is not this deployment's", part
            )
            raise BdaProjectArnRefused(
                "bdaProjectArn must name a Bedrock Data Automation or Textract Insights project in this "
                "deployment's account and Region"
            )


#: The refusal for a named project that another profile the caller may not write
#: uses. It names no other profile, since that profile may be outside the
#: caller's scope.
SHARED_PROJECT_REFUSAL = (
    "Only an Admin can sync this profile with that blueprint project, because "
    "another configuration profile uses it."
)


def _named_project_refusal(
    manager: Optional[ConfigurationManager],
    arn: str,
    version_name: str,
    allowed_versions: Any,
) -> Optional[str]:
    """Why a caller who is not an Admin may not sync ``version_name`` with ``arn``.

    A sync writes the project's blueprints, so naming a project is a write to
    every profile that uses it: each profile this deployment associates with the
    project (``ConfigurationManager.profiles_for_bda_project``) other than
    ``version_name`` must be one the caller could write itself, inside their
    configuration scope and not Admin-only (``profile_write_refusal``). A project
    no other profile uses is the caller's to link. Fails closed when the
    deployment's records cannot be read.
    """
    if manager is None:
        return SHARED_PROJECT_REFUSAL
    try:
        others = [
            profile
            for profile in manager.profiles_for_bda_project(arn)
            if profile != version_name
        ]
        for profile in others:
            if not scope_allows(allowed_versions, profile):
                return SHARED_PROJECT_REFUSAL
            if manager.profile_write_refusal(profile):
                return SHARED_PROJECT_REFUSAL
    except Exception as e:  # noqa: BLE001 - cannot tell is a refusal
        logger.error("Could not read which profiles use the named project: %s", e)
        return SHARED_PROJECT_REFUSAL
    return None


def handler(event: Dict[str, Any], context) -> Dict[str, Any]:
    """
    Synchronous BDA/IDP sync resolver with bidirectional support.

    BDA project ARN resolution order:
    1. Explicit bdaProjectArn from UI arguments (user-provided)
    2. Version tracking table (previously linked project)
    3. Auto-create new project (for idp_to_bda direction)

    Supports four sync directions:
    - "bda_to_idp": Sync from BDA blueprints to IDP classes (read BDA, update IDP)
    - "idp_to_bda": Sync from IDP classes to BDA blueprints (read IDP, update BDA)
    - "bidirectional": Sync both directions (default for backward compatibility)
    - "cleanup_orphaned": Delete orphaned BDA blueprints not in current IDP config
    """
    # Bound before the try so the handler of last resort can still ask the service
    # whether the sync left a blueprint behind. The deletes run before the last two
    # steps of a sync, both of which can raise, so "the sync raised" does not mean
    # "nothing was removed from the project".
    bda_service = None
    # Named once the project is resolved; before that a failure says "blueprint".
    service = "blueprint"

    try:
        logger.info("Starting BDA/IDP sync")
        # NOTE: do NOT log full event — it contains identity.claims which
        # carries Cognito PII. Log only the resolver-specific arguments.
        logger.info(
            "syncBdaIdp invoked by operation=%s",
            (event.get("info") or {}).get("fieldName", "unknown"),
        )

        # Get arguments
        arguments = event.get("arguments", {})
        sync_direction = arguments.get("direction", "bidirectional")
        sync_mode = arguments.get("syncMode", "replace")  # 'replace' or 'merge'
        versionName = arguments.get("versionName", "default")
        explicit_bda_arn = arguments.get("bdaProjectArn")  # Optional: user-provided ARN
        save_arn = arguments.get(
            "saveArn", True
        )  # Whether to save the ARN to version tracking

        # Defense-in-depth RBAC: syncBdaIdp is an Admin+Author operation. The
        # schema enforces this via @aws_cognito_user_pools(cognito_groups), but
        # we also gate it server-side so a Viewer can never reach it even if the
        # schema directive is missing/misconfigured.
        caller = _get_caller_info(event)
        if not ({"Admin", "Author"}.intersection(caller["groups"])):
            logger.warning(
                "Forbidden: caller %s (groups=%s) attempted syncBdaIdp",
                caller["email"],
                caller["groups"],
            )
            return {
                "success": False,
                "error": {
                    "type": "Unauthorized",
                    "message": "syncBdaIdp requires Admin or Author group",
                },
            }

        # RBAC: scope-enforce for non-admins. An Author with restricted
        # `allowedConfigVersions` must not be able to invoke syncBdaIdp
        # against a version (and its linked BDA project) outside their
        # scope. Admins are unrestricted.
        allowed_versions = None
        if not caller["is_admin"]:
            # Fails CLOSED: a scope that cannot be *evaluated* is not a caller
            # without restrictions (AUTH.T07). The denial uses this resolver's
            # in-band Unauthorized shape, the same one an out-of-scope version
            # gets, so the UI renders it identically.
            try:
                allowed_versions = _get_user_allowed_config_versions(
                    caller["email"], caller.get("sub", "")
                )
            except ScopeLookupError as e:
                logger.error(
                    "Denying syncBdaIdp: config-version scope could not be "
                    "resolved: %s",
                    e,
                )
                return {
                    "success": False,
                    "error": {
                        "type": "Unauthorized",
                        "message": (
                            "Access denied: your configuration scope could not "
                            "be verified"
                        ),
                    },
                    "processedClasses": [],
                    "direction": sync_direction,
                }
            if not scope_allows(allowed_versions, versionName):
                logger.warning(
                    "Rejecting syncBdaIdp: caller %s is scoped to %s but requested "
                    "versionName=%r",
                    caller["email"],
                    sorted(allowed_versions),
                    versionName,
                )
                return {
                    "success": False,
                    "error": {
                        "type": "Unauthorized",
                        "message": (
                            f"Access denied: version '{versionName}' is not in "
                            "your allowed scope"
                        ),
                    },
                    "processedClasses": [],
                    "direction": sync_direction,
                }
            # Every direction writes the profile: the two sync directions its
            # classes and its BDA link, cleanup_orphaned the BDA link it records
            # after cleaning up. So each follows the rule every profile write
            # does: `default`, a stack-managed profile and a profile that does
            # not exist are written by Admins only.
            refusal = ConfigurationManager().profile_write_refusal(versionName)
            if refusal:
                logger.warning(
                    "Rejecting syncBdaIdp into versionName=%r: %s",
                    versionName,
                    refusal,
                )
                return {
                    "success": False,
                    "error": {"type": "Unauthorized", "message": refusal},
                    "processedClasses": [],
                    "direction": sync_direction,
                }

        logger.info(
            f"Sync direction: {sync_direction}, mode: {sync_mode}, "
            f"version: {versionName}, explicit ARN: {explicit_bda_arn}"
        )

        # Initialize ConfigurationManager for BDA project tracking
        config_table = os.environ.get("CONFIGURATION_TABLE_NAME")
        manager = (
            ConfigurationManager(table_name=config_table) if config_table else None
        )

        # The profile must exist before anything below reads its project or writes
        # its tracking row, for every direction and every caller, Admins included.
        # A profile that does not exist read as one with no classes: the cleanup
        # then deleted every blueprint the stack owns, and a sync created a project
        # and a tracking row for a name no profile has. The SDK refuses the same
        # inputs with the same message (`missing_profile_refusal`).
        # Without a configuration table nothing can say whether it exists, and the
        # blueprint service reads that same table, so that is refused too.
        if manager is None:
            refusal_type = "CONFIGURATION_ERROR"
            refusal = (
                "The configuration table is not configured, so whether "
                f"configuration profile '{versionName}' exists cannot be checked. "
                "Nothing was changed."
            )
        else:
            refusal_type = "NOT_FOUND"
            refusal = missing_profile_refusal(manager, versionName, sync_direction)
        if refusal:
            logger.warning(
                "Rejecting syncBdaIdp for versionName=%r: %s", versionName, refusal
            )
            return {
                "success": False,
                "error": {"type": refusal_type, "message": refusal},
                "processedClasses": [],
                "direction": sync_direction,
            }

        # `manager` is not None from here on (refused above); the `if manager` tests
        # below predate that refusal and are kept as defence in depth.

        # Resolve BDA project ARN using priority chain
        bda_project_arn = None
        arn_source = None
        # The service a project is created on (blueprint_service), and the one a linked
        # project must belong to before an IDP-to-service sync writes it.
        backend = (
            configured_backend_for_version(manager, versionName)
            if manager
            else BACKEND_BDA
        )

        # Check for CREATE_NEW sentinel — user explicitly wants a new BDA project
        force_create_new = explicit_bda_arn == "CREATE_NEW"
        if force_create_new:
            explicit_bda_arn = None  # Clear sentinel so it's not used as an ARN
            logger.info(
                "User requested CREATE_NEW — will force-create a new BDA project"
            )

        # Priority 1: Explicit ARN from UI (skip if CREATE_NEW was requested)
        if explicit_bda_arn and not force_create_new:
            _require_own_bda_project_arn(explicit_bda_arn, context)
            if not caller["is_admin"]:
                refusal = _named_project_refusal(
                    manager, explicit_bda_arn, versionName, allowed_versions
                )
                if refusal:
                    logger.warning(
                        "Rejecting syncBdaIdp into versionName=%r: the named "
                        "project is used by a profile the caller may not write",
                        versionName,
                    )
                    return {
                        "success": False,
                        "error": {"type": "Unauthorized", "message": refusal},
                        "processedClasses": [],
                        "direction": sync_direction,
                    }
            bda_project_arn = explicit_bda_arn
            arn_source = "user-provided"
            logger.info(f"Using user-provided BDA project ARN: {bda_project_arn}")

        # Priority 2: Version tracking table (skip if CREATE_NEW was requested)
        if not bda_project_arn and not force_create_new and manager:
            tracked_arn = manager.get_bda_project_arn(versionName)
            if (
                tracked_arn
                and backend_for_project_arn(tracked_arn) != backend
                and sync_direction in ("idp_to_bda", "bidirectional")
            ):
                # The profile now selects the other service. Its classes are synced
                # to a project on that service, created below; the old project is
                # left untouched rather than deleted.
                logger.info(
                    f"Version '{versionName}' selects blueprint_service={backend} but is "
                    f"linked to {tracked_arn}; creating a project on {backend}"
                )
                tracked_arn = None
            if tracked_arn:
                bda_project_arn = tracked_arn
                arn_source = "version-tracking"
                logger.info(
                    f"Using tracked BDA project ARN for version '{versionName}': {bda_project_arn}"
                )

        # Priority 3: Auto-create for idp_to_bda or bidirectional (or when CREATE_NEW forced)
        if not bda_project_arn and (
            force_create_new or sync_direction in ("idp_to_bda", "bidirectional")
        ):
            logger.info(
                f"No BDA project found, auto-creating for version '{versionName}'"
            )
            if manager:
                manager.set_bda_sync_status(versionName, "creating")
            try:
                bda_service = BlueprintService(backend=backend)
                bda_project_arn = bda_service.get_or_create_project_for_version(
                    versionName
                )
                arn_source = "auto-created"
                logger.info(
                    f"Auto-created BDA project for version '{versionName}': {bda_project_arn}"
                )
            except Exception as e:
                detail = caller_safe_error_message(
                    e,
                    operation="syncBdaIdp project creation",
                    context=context,
                    event=event,
                )
                if manager:
                    manager.set_bda_sync_status(versionName, "error")
                return {
                    "success": False,
                    "error": {
                        "type": "CONFIGURATION_ERROR",
                        "message": f"Failed to create the {service_label(backend)} project for version '{versionName}'. {detail}",
                    },
                    "processedClasses": [],
                    "direction": sync_direction,
                }

        # No ARN available for bda_to_idp — need user to provide one
        if not bda_project_arn:
            return {
                "success": False,
                "error": {
                    "type": "CONFIGURATION_ERROR",
                    "message": f"No blueprint project linked to version '{versionName}'. "
                    "Provide a project ARN, or sync the profile's blueprints first to "
                    "create one.",
                },
                "processedClasses": [],
                "direction": sync_direction,
            }

        # The service the project belongs to, as every message below names it.
        service = service_label(backend_for_project_arn(bda_project_arn))

        # Initialize BDA service with the resolved project ARN
        bda_service = BlueprintService(dataAutomationProjectArn=bda_project_arn)
        bda_service.dataAutomationProjectArn = bda_project_arn

        # Handle cleanup_orphaned direction separately
        if sync_direction == "cleanup_orphaned":
            logger.info("Executing orphaned blueprint cleanup")
            cleanup_result = bda_service.cleanup_orphaned_blueprints(
                version=versionName
            )

            # Update tracking
            if manager and save_arn:
                manager.set_bda_project_arn(versionName, bda_project_arn, "synced")

            return {
                "success": cleanup_result.get("success", False),
                "message": cleanup_result.get("message", ""),
                "processedClasses": [],
                "direction": sync_direction,
                "bdaProjectArn": bda_project_arn,
                "bdaSyncStatus": "synced",
                "cleanupDetails": {
                    "deletedCount": cleanup_result.get("deleted_count", 0),
                    "failedCount": cleanup_result.get("failed_count", 0),
                    "details": cleanup_result.get("details", []),
                },
            }

        # Execute the sync operation with direction and mode parameters
        result = bda_service.create_blueprints_from_custom_configuration(
            sync_direction=sync_direction, version=versionName, sync_mode=sync_mode
        )

        logger.info(f"BDA Service results: {result}")

        # A replace-mode sync removes a blueprint from the project before deleting it,
        # so a delete that fails leaves one in the account that no project-scoped read
        # can see. The sync records it on the profile's tracking row, and only the
        # orphaned-blueprint cleanup, which reads that record, will find it. It belongs to no
        # document class, so it is absent from the per-class result above; without
        # this it reached CloudWatch and nowhere the user looks.
        #
        # Carried on `message` rather than as a new response field because that is what
        # the UI already renders, and the literal "WARNING" is load-bearing there: a
        # sync message containing it is left on screen instead of being auto-dismissed
        # after five seconds.
        orphaned_arns = list(bda_service.orphaned_blueprint_arns)
        orphan_detail = ""
        if orphaned_arns:
            # Named individually up to a limit. A sync that left dozens produces one
            # unreadable multi-kilobyte alert otherwise, and the count plus the remedy
            # is what the reader acts on; every ARN is in the log line below.
            shown = orphaned_arns[:ORPHAN_ARNS_IN_MESSAGE]
            listed = ", ".join(shown)
            if len(orphaned_arns) > len(shown):
                listed += f", and {len(orphaned_arns) - len(shown)} more (see the logs)"
            orphan_detail = (
                f". WARNING: {len(orphaned_arns)} blueprint(s) were removed from the "
                f"{service} project but could not be deleted, so they remain in the "
                f"account, "
                f"and count against the blueprint limit. When this stack created the "
                f"profile's project they are removed by the orphaned-blueprint "
                f"cleanup — this "
                f"same operation with direction 'cleanup_orphaned'. Affected: "
                f"{listed}"
            )
            logger.error(
                f"Sync left {len(orphaned_arns)} orphaned blueprint(s): {orphaned_arns}"
            )

        # Extract processed class names and warnings for response
        sync_failed_classes = []
        sync_succeeded_classes = []
        all_warnings = []
        failure_reasons = []

        # A class with no field a blueprint can hold is not sent to BDA (issue
        # #1755). Its entry is a success, but it is neither synced nor failed, so
        # it is counted apart and named in every outcome's message.
        unsent_classes = classes_not_sent(result)
        unsent_detail = (
            f". WARNING: {len(unsent_classes)} document class(es) were not sent "
            f"to {service} because they have no field a blueprint can hold, and "
            f"{service} rejects a blueprint with none: {', '.join(unsent_classes)}"
            if unsent_classes
            else ""
        )

        if isinstance(result, list):
            for item in result:
                if classes_not_sent([item]):
                    all_warnings.extend(item.get("warnings", []))
                elif item.get("status") == "success":
                    sync_succeeded_classes.append(item.get("class"))
                    # Collect warnings (skipped properties) for this class
                    item_warnings = item.get("warnings", [])
                    all_warnings.extend(item_warnings)
                else:
                    class_name = item.get("class", "Unknown")
                    sync_failed_classes.append(class_name)
                    # Surface why, so the user isn't left with a bare failed
                    # count and a CloudWatch hunt for the actual API error.
                    reason = item.get("error")
                    if reason:
                        failure_reasons.append(f"{class_name}: {reason}")

        failure_detail = f" ({'; '.join(failure_reasons)})" if failure_reasons else ""

        logger.info(
            f"BDA/IDP sync completed. Direction: {sync_direction}, Succeeded: {len(sync_succeeded_classes)}, Failed: {len(sync_failed_classes)}"
        )

        # Update BDA project tracking in version table
        sync_status = "synced" if len(sync_failed_classes) == 0 else "partial"
        if manager and save_arn:
            try:
                manager.set_bda_project_arn(versionName, bda_project_arn, sync_status)
                logger.info(
                    f"Updated BDA tracking for version '{versionName}': {sync_status}"
                )
            except Exception as e:
                logger.warning(f"Failed to update BDA tracking: {e}")

        # Handle different scenarios
        if len(sync_succeeded_classes) == 0 and len(sync_failed_classes) > 0:
            # Complete failure
            if manager:
                manager.set_bda_sync_status(versionName, "error")
            return {
                "success": False,
                "message": f"Synchronization failed for all {len(sync_failed_classes)} document classes.{failure_detail}{unsent_detail}{orphan_detail}",
                "processedClasses": [],
                "direction": sync_direction,
                "bdaProjectArn": bda_project_arn,
                "bdaSyncStatus": "error",
                "error": {
                    # Reasons live on top-level `message`; keep error.message
                    # to a short shape so a UI rendering both fields doesn't
                    # duplicate the same failure-reasons text twice.
                    # Round-7 review fix.
                    #
                    # The orphan warning is the exception, and deliberately appears in
                    # both fields on this branch: the web UI's failure path renders
                    # `error.message` and falls back to `message` only when it is
                    # absent, so text that is only on `message` here is in the response
                    # and invisible. `message` keeps it as the complete record.
                    "type": "SYNC_ERROR",
                    "message": (
                        f"Failed to sync classes: "
                        f"{', '.join(sync_failed_classes)}{unsent_detail}"
                        f"{orphan_detail}"
                    ),
                },
            }
        elif len(sync_failed_classes) > 0:
            # Partial failure
            return {
                "success": True,  # Partial success
                "message": f"Successfully synchronized {len(sync_succeeded_classes)} document classes. Failed to sync {len(sync_failed_classes)} classes: {', '.join(sync_failed_classes)}{failure_detail}{unsent_detail}{orphan_detail}",
                "processedClasses": sync_succeeded_classes,
                "direction": sync_direction,
                "bdaProjectArn": bda_project_arn,
                "bdaSyncStatus": "partial",
                "error": {
                    "type": "PARTIAL_SYNC_ERROR",
                    "message": f"Failed to sync classes: {', '.join(sync_failed_classes)}",
                },
            }
        else:
            # Complete success
            direction_label = {
                "bda_to_idp": f"from the {service} project",
                "idp_to_bda": f"to the {service} project",
                "bidirectional": f"in both directions with the {service} project",
            }.get(sync_direction, sync_direction)

            # Build message with warning info if any
            message = f"Successfully synchronized {len(sync_succeeded_classes)} document classes {direction_label}"
            # A class not sent at all is reported as a class, above, not as a
            # dropped property.
            message += unsent_detail
            property_warnings = [
                w for w in all_warnings if w.get("type") != EMPTY_BLUEPRINT_WARNING
            ]
            if property_warnings:
                # Group warnings by class for cleaner reporting
                warnings_by_class = {}
                for w in property_warnings:
                    cls = w.get("class", "Unknown")
                    if cls not in warnings_by_class:
                        warnings_by_class[cls] = []
                    warnings_by_class[cls].append(w.get("property", "unknown"))

                warning_details = []
                for cls, props in warnings_by_class.items():
                    warning_details.append(f"{cls}: {', '.join(props)}")

                # The per-property reason is on each entry of the `warnings` array.
                # This summary covers all of them, which is why it no longer names
                # only the definition-level nesting limit: a property nested at the
                # top level, and one whose value is not a schema object at all, are
                # also dropped and are also reported here.
                message += (
                    f". WARNING: Some properties were skipped and are not part of "
                    f"the extraction contract. Most are a current blueprint limitation - "
                    f"objects and arrays nested inside objects are not yet "
                    f"supported - and can be included by flattening the schema so "
                    f"the nested structures sit in top-level $defs. See the "
                    f"warnings list for the reason per property. "
                    f"Skipped: {'; '.join(warning_details)}"
                )

            message += orphan_detail

            response = {
                "success": True,
                "message": message,
                "processedClasses": sync_succeeded_classes,
                "direction": sync_direction,
                "bdaProjectArn": bda_project_arn,
                "bdaSyncStatus": "synced",
            }

            # Add warnings array if any exist
            if all_warnings:
                response["warnings"] = all_warnings

            return response

    except BdaProjectArnRefused as e:
        # The caller's input, refused with its own message: a 400 at the dispatcher,
        # which maps a resolver's ValueError by that class name.
        raise ValueError(str(e)) from None
    except Exception as e:
        detail = caller_safe_error_message(
            e, operation="syncBdaIdp", context=context, event=event
        )
        # Guarded on `bda_service` rather than on the attribute. A `getattr` default
        # covers the `None` case too, but it also covers an attribute that has gone
        # missing — which would report no orphans, silently and forever, and that is the
        # exact failure this change exists to remove.
        failed_orphans = (
            list(bda_service.orphaned_blueprint_arns) if bda_service is not None else []
        )
        orphan_note = ""
        if failed_orphans:
            logger.error(
                f"The failed sync left {len(failed_orphans)} orphaned "
                f"blueprint(s): {failed_orphans}"
            )
            orphan_note = (
                f" WARNING: it also left {len(failed_orphans)} blueprint(s) removed "
                f"from the {service} project but not deleted. When this stack created the "
                f"profile's project, run this operation with direction "
                f"'cleanup_orphaned' to remove them; otherwise delete them yourself."
            )
        return {
            "success": False,
            "error": {
                "type": "SYNC_ERROR",
                "message": f"Sync operation failed. {detail}{orphan_note}",
            },
            "processedClasses": [],
            "direction": arguments.get("direction", "bidirectional")
            if "arguments" in event
            else "bidirectional",
        }
