# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Delete a configuration profile with the Blueprint mode project it owns.

One implementation for every caller: the web UI's ``deleteConfigVersion``
(configuration resolver) and the SDK's ``config.delete``, which
``idp-cli config-delete`` calls.

A profile's ``BdaProjectArn`` can name any Bedrock Data Automation or Textract
Insights project in the account and Region, so the project is deleted with the
profile only when this deployment created it for that profile and no other
profile links it (``ConfigurationManager.bda_project_owned_by``). The project's
blueprints are deleted after it, each only when its name carries this stack's
prefix (IDP created it) and no other project this deployment links or tracks
associates it. Anything that cannot be read leaves the project or the
blueprints in place, and a delete that fails is reported as a warning, never as
deleted.

Everything about the project is read **before** the profile is deleted, and the
project is deleted only **after** the profile delete succeeded: the profile row
holds the project's ARN, and a profile the manager refuses to delete (the active
one, say) keeps a working project.

A profile that a configuration prefix mapping or an attribute mapping names is
refused before anything is read or deleted (:func:`refuse_while_mapped`), and so
is one whose mappings cannot be read. The refusal lives here rather than in one
caller so that the web UI and ``idp-cli config-delete`` cannot disagree about it.

The stack whose blueprints are recognised can be passed in (``stack_name``). The
SDK passes it, so one process deleting profiles of several stacks never applies
one stack's name to another's blueprints. When it is omitted, as the configuration
resolver omits it, ``BlueprintService`` reads ``STACK_NAME`` from the environment,
which is correct in a Lambda that serves one stack.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set

from idp_common.config.constants import CONFIG_TYPE_CONFIG

logger = logging.getLogger(__name__)

#: The ConfigurationTable rows that record a project this deployment created,
#: one prefix per blueprint service (``BlueprintService._tracking_prefix``).
TRACKING_PREFIXES = ("BdaProject#", "TextractInsightsProject#")


class ProfileDeleteRefused(Exception):
    """The profile was not deleted, and nothing else was either.

    ``error_type`` is the API error type the web UI's resolver returns:
    ``ValidationError`` when a mapping names the profile, ``Error`` when the
    mappings could not be read.
    """

    def __init__(self, message: str, *, error_type: str = "ValidationError"):
        super().__init__(message)
        self.message = message
        self.error_type = error_type


def refuse_while_mapped(
    manager: Any,
    version: str,
    *,
    prefix_mapping_store: Any = None,
    attribute_mapping_store: Any = None,
) -> None:
    """Raise :class:`ProfileDeleteRefused` while a mapping names ``version``.

    Deleting the profile anyway drops every revision body
    (``ConfigRevisionStore.delete_profile`` spares no pinned one), leaving a
    mapping that is still listed as configured and resolves to nothing: every
    document arriving at that prefix, or carrying that attribute, would then
    process under the default configuration. A mapping is an operator's routing
    decision, so it is refused rather than deleted on their behalf. A disabled
    mapping refuses too, because re-enabling it later would resolve to nothing.

    Fails **closed**, unlike the ingest path: this precedes an irreversible
    delete, so "cannot tell whether a mapping depends on it" must not read as
    "nothing does".
    """
    from idp_common.config.attribute_mappings import AttributeMappingStore
    from idp_common.config.prefix_mappings import PrefixMappingStore

    prefixes = prefix_mapping_store or PrefixMappingStore(manager.table)
    attributes = attribute_mapping_store or AttributeMappingStore(manager.table)
    try:
        naming = [
            entry["prefix"]
            for entry in prefixes.list()
            if entry["configProfile"] == version
        ] + [
            # Named by key only: the mapped value is document data.
            f"attribute {entry['attributeKey']!r}"
            for entry in attributes.list()
            if entry["configProfile"] == version
        ]
    except Exception as e:  # noqa: BLE001 - fail closed: refuse the delete
        logger.error(
            f"Could not read the configuration prefix or attribute mappings "
            f"while deleting '{version}': {e}"
        )
        raise ProfileDeleteRefused(
            "Could not confirm whether a configuration prefix or attribute "
            "mapping depends on this profile, so it was not deleted. Retry.",
            error_type="Error",
        ) from e
    if naming:
        raise ProfileDeleteRefused(
            f"Cannot delete profile '{version}': it is assigned by "
            f"{len(naming)} configuration mapping(s) "
            f"({', '.join(sorted(naming))}). Delete or repoint them first "
            "on the Prefix Mappings page, which lists both kinds."
        )


@dataclass
class ProfileDeleteResult:
    """What deleting a profile did to its linked project.

    ``message`` is the text the delete response appends after the profile's own
    sentence: what happened to the linked project, starting with a space, or ""
    when the profile links none.
    """

    message: str = ""
    project_arn: Optional[str] = None
    project_deleted: bool = False
    blueprints_deleted: List[str] = field(default_factory=list)
    blueprints_kept: List[str] = field(default_factory=list)


@dataclass
class _Plan:
    arn: Optional[str] = None
    owned: bool = False
    note: str = ""
    #: The project's blueprints, ``arn -> version``; None when they could not be
    #: read, which keeps every one of them.
    blueprints: Optional[Dict[str, Any]] = None
    #: Blueprints another project associates; None when that could not be read.
    in_use_elsewhere: Optional[Set[str]] = None


def _service_for(arn: str, region: Optional[str], stack_name: Optional[str] = None):
    from idp_common.blueprints.service import BlueprintService

    return BlueprintService(
        dataAutomationProjectArn=arn, region=region, stack_name=stack_name
    )


def _blueprint_arns(service: Any, project_arn: str) -> Dict[str, Any]:
    """``arn -> version`` of the blueprints ``project_arn`` associates. Raises
    when the project cannot be read."""
    listing = service.blueprint_creator.list_blueprints(project_arn, "LIVE") or {}
    found: Dict[str, Any] = {}
    for item in listing.get("blueprints") or []:
        arn = item.get("blueprintArn") if isinstance(item, dict) else None
        if arn:
            found[arn] = item.get("blueprintVersion")
    return found


def _other_project_arns(manager: Any, project_arn: str) -> Set[str]:
    """Every other project a profile links or this deployment records. Raises
    when the table cannot be read."""
    others: Set[str] = set()
    scan_kwargs: Dict[str, Any] = {
        "ConsistentRead": True,
        "ProjectionExpression": "#c, BdaProjectArn, ProjectArn",
        "ExpressionAttributeNames": {"#c": "Configuration"},
    }
    while True:
        response = manager.table.scan(**scan_kwargs)
        for item in response.get("Items", []):
            key = str(item.get("Configuration") or "")
            if key.startswith(f"{CONFIG_TYPE_CONFIG}#"):
                arn = item.get("BdaProjectArn")
            elif key.startswith(TRACKING_PREFIXES):
                arn = item.get("ProjectArn")
            else:
                continue
            if arn and arn != project_arn:
                others.add(str(arn))
        last_key = response.get("LastEvaluatedKey")
        # A page key is a dict; anything else ends the scan rather than looping.
        if not isinstance(last_key, dict) or not last_key:
            return others
        scan_kwargs["ExclusiveStartKey"] = last_key


def blueprints_in_use_elsewhere(
    manager: Any,
    project_arn: Optional[str],
    *,
    region: Optional[str] = None,
    stack_name: Optional[str] = None,
    service_factory: Optional[Callable[[str], Any]] = None,
) -> Set[str]:
    """The blueprints a project other than ``project_arn`` associates: one a
    profile links or this deployment records. Raises when any of them cannot be
    read, so "cannot tell" never reads as "unused"."""
    factory = service_factory or (lambda arn: _service_for(arn, region, stack_name))
    in_use: Set[str] = set()
    for other in _other_project_arns(manager, project_arn or ""):
        try:
            in_use.update(_blueprint_arns(factory(other), other))
        except Exception as e:  # noqa: BLE001 - only "not found" is skipped
            # A project that no longer exists uses no blueprint. A tracking row
            # can outlive its project (BlueprintService.delete_project keeps
            # going when the row's removal fails), and failing on it would stop
            # every later delete from removing a blueprint. Any other failure
            # still means "cannot tell".
            if not _is_not_found(e):
                raise
            logger.info(f"Project {other} no longer exists; it uses no blueprint")
    return in_use


def _is_not_found(error: BaseException) -> bool:
    response = getattr(error, "response", None)
    code = (
        (response or {}).get("Error", {}).get("Code")
        if isinstance(response, dict)
        else None
    )
    return code in ("ResourceNotFoundException", "NotFoundException")


def _plan(manager: Any, version: str, service_factory: Callable[[str], Any]) -> _Plan:
    try:
        arn = manager.get_bda_project_arn(version, raise_errors=True)
    except Exception as e:  # noqa: BLE001 - the profile delete still proceeds
        logger.warning(f"Error checking BDA project for version {version}: {e}")
        return _Plan(
            note=(
                " Warning: could not read whether a BDA project is linked to this "
                "profile, so none was deleted."
            )
        )
    # The row's attribute is a string; anything else names no project.
    if not isinstance(arn, str) or not arn:
        return _Plan()
    try:
        owned = manager.bda_project_owned_by(version, arn)
    except Exception as e:  # noqa: BLE001 - fail closed: keep the project
        logger.warning(
            f"Could not confirm that BDA project {arn} belongs to profile "
            f"'{version}', so it was left in place: {e}"
        )
        owned = False
    if not owned:
        logger.info(
            f"Leaving linked BDA project {arn} in place: profile '{version}' "
            f"did not create it, or another profile links it"
        )
        return _Plan(
            arn=arn,
            note=(
                f" Linked BDA project left in place, because it was not created for "
                f"this profile or another profile links it: {arn}"
            ),
        )
    plan = _Plan(arn=arn, owned=True)
    try:
        service = service_factory(arn)
        plan.blueprints = _blueprint_arns(service, arn)
        plan.in_use_elsewhere = blueprints_in_use_elsewhere(
            manager, arn, service_factory=service_factory
        )
    except Exception as e:  # noqa: BLE001 - fail closed: keep the blueprints
        logger.warning(
            f"Could not read which blueprints project {arn} or the other "
            f"projects use, so its blueprints are kept: {e}"
        )
    return plan


def _delete_blueprints(service: Any, plan: _Plan, result: ProfileDeleteResult) -> None:
    candidates = plan.blueprints or {}
    if plan.blueprints is None or plan.in_use_elsewhere is None:
        result.blueprints_kept = sorted(candidates)
        result.message += (
            " Warning: could not read which blueprints the project or the other "
            "projects use, so its blueprints were left in place."
        )
        return
    if not candidates:
        return
    prefix = getattr(service, "blueprint_name_prefix", "") or ""
    # The names of this stack's blueprints, read once. An empty prefix would
    # match every blueprint in the account, so without one nothing is deleted.
    if not prefix:
        result.blueprints_kept = sorted(candidates)
        result.message += (
            " Warning: the stack name is not known here, so whether this stack "
            "created the project's blueprints could not be read and they were "
            "left in place."
        )
        return
    try:
        listed = service.blueprint_creator.list_all_blueprints_with_prefix(
            f"{prefix}-", strict=True
        )
        ours = {bp.get("blueprintArn") for bp in listed or [] if bp}
    except Exception as e:  # noqa: BLE001 - fail closed: keep the blueprints
        logger.warning(f"Could not list this stack's blueprints: {e}")
        result.blueprints_kept = sorted(candidates)
        result.message += (
            " Warning: could not list this stack's blueprints, so the "
            "project's blueprints were left in place."
        )
        return
    failed: List[str] = []
    for arn, bp_version in sorted(candidates.items()):
        if arn not in ours or arn in plan.in_use_elsewhere:
            result.blueprints_kept.append(arn)
            continue
        try:
            deleted = service.blueprint_creator.delete_blueprint(arn, bp_version)
        except Exception as e:  # noqa: BLE001 - reported as a warning below
            logger.warning(f"Failed to delete blueprint {arn}: {e}")
            deleted = False
        if deleted:
            result.blueprints_deleted.append(arn)
        else:
            failed.append(arn)
    if result.blueprints_deleted:
        result.message += (
            f" Deleted {len(result.blueprints_deleted)} of its blueprints."
        )
    if result.blueprints_kept:
        result.message += (
            f" Left {len(result.blueprints_kept)} of its blueprints in place, "
            "because this stack did not create them or another project uses them."
        )
    if failed:
        result.blueprints_kept.extend(failed)
        result.message += (
            f" Warning: failed to delete {len(failed)} of its blueprints: "
            + ", ".join(failed)
        )


def delete_profile(
    manager: Any,
    version: str,
    *,
    delete_linked_project: bool = True,
    region: Optional[str] = None,
    stack_name: Optional[str] = None,
    service_factory: Optional[Callable[[str], Any]] = None,
    prefix_mapping_store: Any = None,
    attribute_mapping_store: Any = None,
) -> ProfileDeleteResult:
    """Delete profile ``version`` and, when it owns one, its linked project.

    ``manager`` is a ``ConfigurationManager``. Raises
    :class:`ProfileDeleteRefused` while a prefix or attribute mapping names the
    profile, or when the mappings cannot be read. The profile delete itself
    raises as ``ConfigurationManager.delete_configuration`` does (the default or
    the active profile, a profile that does not exist). Either way nothing is
    deleted.

    ``stack_name`` is the stack whose blueprint names mark the blueprints it
    created; when omitted, ``BlueprintService`` reads ``STACK_NAME`` from the
    environment, which is what a Lambda in the stack has. The mapping stores are
    built on ``manager.table`` unless given.
    """
    refuse_while_mapped(
        manager,
        version,
        prefix_mapping_store=prefix_mapping_store,
        attribute_mapping_store=attribute_mapping_store,
    )
    factory = service_factory or (lambda arn: _service_for(arn, region, stack_name))
    plan = _plan(manager, version, factory) if delete_linked_project else _Plan()
    manager.delete_configuration(CONFIG_TYPE_CONFIG, version=version)
    result = ProfileDeleteResult(message=plan.note, project_arn=plan.arn)
    if not plan.owned or not plan.arn:
        return result
    logger.info(f"Attempting to delete linked BDA project: {plan.arn}")
    service = None
    try:
        service = factory(plan.arn)
        deleted = service.delete_project(plan.arn)
    except Exception as e:  # noqa: BLE001 - reported as a warning below
        logger.warning(f"Failed to delete BDA project {plan.arn}: {e}")
        deleted = False
    if not deleted:
        result.message = f" Warning: Failed to delete linked BDA project: {plan.arn}"
        result.blueprints_kept = sorted(plan.blueprints or {})
        return result
    logger.info(f"Successfully deleted BDA project: {plan.arn}")
    result.project_deleted = True
    result.message = f" Linked BDA project deleted: {plan.arn}"
    _delete_blueprints(service, plan, result)
    return result
