# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Delete the Bedrock Data Automation projects and blueprints a stack created.

A configuration profile in Blueprint mode with Bedrock Data Automation (the
default ``blueprint_service``) gets a BDA project from the blueprint sync
(``idp_common.blueprints.service``), named ``<stack>-<version>``, and one
blueprint per document class, named ``<stack>-<class>-<hash>``, associated at a
version in that project. The sync records each project in the stack's
configuration table under ``BdaProject#<version>``. None of this is a
CloudFormation resource, so the stack delete does not remove it.

The delete used to remove every project and custom blueprint in the account
whose name started with ``<stack>-``. One stack name followed by a hyphen also
starts the name of any stack that extends it (``IDP`` and ``IDP-DEV``, ``IDP1``
and ``IDP1-TF``), so deleting the shorter one deleted the other deployment's
projects and blueprints while it was running (#3058). This module applies the
rules :mod:`idp_sdk._core.textract_insights_cleanup` applies to Amazon Textract
Insights, and the split around the stack delete is the same: read the records
with :func:`read_owned_projects` before the delete, while the configuration
table still answers, and call :func:`delete_owned_projects` only once the stack
is ``DELETE_COMPLETE``.

Nothing is deleted that cannot be tied to the stack:

* a project only when the stack's configuration table recorded it, its recorded
  name carries the stack's prefix, and the service still reports it under that
  name;
* a blueprint only when one of those projects associated it, it is not an
  AWS-managed blueprint, its name carries the stack's prefix, and no project
  left in the account, in either stage, still associates it.

A blueprint the sync created but no recorded project associates any more is
therefore left in place: nothing that can be read ties it to this stack rather
than to another whose name extends this one.

Each blueprint's versions are deleted before the blueprint, because BDA refuses
to delete a blueprint that still has one. Both functions never raise.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from idp_sdk._core.textract_insights_cleanup import (
    BLUEPRINT_VERSION_LIMIT,
    CleanupReport,
    OwnedProject,
    read_recorded_projects,
)

logger = logging.getLogger(__name__)

#: The configuration-table row family the blueprint sync records its BDA
#: projects under (``BlueprintService._tracking_prefix``).
PROJECT_ROW_PREFIX = "BdaProject#"

#: An AWS-managed (public) blueprint's ARN carries this, and one is never
#: deleted whatever its name.
AWS_MANAGED_BLUEPRINT_MARKER = ":aws:blueprint/"

LABEL = "Bedrock Data Automation"


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str(response.get("Error", {}).get("Code", ""))


def read_owned_projects(
    cfn: Any, dynamodb_client: Callable[[], Any], stack_name: str
) -> Tuple[List[OwnedProject], List[str]]:
    """The BDA projects ``stack_name``'s configuration table records.

    Call it before the stack delete. Returns ``(projects, findings)``; a row
    whose name does not carry the stack's prefix is left out and reported.
    Never raises.
    """
    return read_recorded_projects(
        cfn, dynamodb_client, stack_name, PROJECT_ROW_PREFIX, LABEL
    )


def _associated(project: Dict[str, Any]) -> List[Tuple[str, Optional[str]]]:
    custom = project.get("customOutputConfiguration") or {}
    found = []
    for item in custom.get("blueprints") or []:
        arn = item.get("blueprintArn")
        if arn:
            found.append((arn, item.get("blueprintVersion")))
    return found


def _associated_elsewhere(bda: Any, deleted: Set[str]) -> Set[str]:
    """Every blueprint ARN a project still in the account associates, in either
    stage. Raises.

    ``deleted`` are the projects this run has just deleted, left out even if the
    listing still reports one for a moment after its delete."""
    associated: Set[str] = set()
    # The list call with its own nextToken loop rather than a paginator: the
    # paginator config ships separately from the service model in botocore, and
    # the other callers of this operation do not assume it either.
    summaries: List[Dict[str, Any]] = []
    token = None
    while True:
        kwargs: Dict[str, Any] = {"projectStageFilter": "ALL"}
        if token:
            kwargs["nextToken"] = token
        page = bda.list_data_automation_projects(**kwargs)
        summaries.extend(page.get("projects") or [])
        token = page.get("nextToken")
        if not token:
            break
    for summary in summaries:
        arn = summary.get("projectArn")
        if not arn or arn in deleted:
            continue
        get: Dict[str, Any] = {"projectArn": arn}
        if summary.get("projectStage"):
            get["projectStage"] = summary["projectStage"]
        try:
            project = bda.get_data_automation_project(**get).get("project")
        except Exception as exc:
            if _error_code(exc) == "ResourceNotFoundException":
                continue
            raise
        associated.update(bp for bp, _v in _associated(project or {}))
    return associated


def _delete_blueprint(bda: Any, arn: str, known_versions: Set[int]) -> str:
    """Delete a blueprint's versions, then the blueprint. Returns "" or a reason."""
    try:
        latest = (bda.get_blueprint(blueprintArn=arn).get("blueprint") or {}).get(
            "blueprintVersion"
        )
        if latest and str(latest).isdigit():
            known_versions.add(int(latest))
    except Exception as exc:  # noqa: BLE001 - the deletes below decide
        if _error_code(exc) == "ResourceNotFoundException":
            return ""
    # From the highest version down, at most BLUEPRINT_VERSION_LIMIT of them: the
    # bound limits the number of calls, not which version they start from.
    top = max(known_versions or {1})
    for version in range(top, max(0, top - BLUEPRINT_VERSION_LIMIT), -1):
        try:
            bda.delete_blueprint(blueprintArn=arn, blueprintVersion=str(version))
        except Exception as exc:  # noqa: BLE001 - a missing version is expected
            if _error_code(exc) != "ResourceNotFoundException":
                return f"version {version} not deleted: {exc}"
    try:
        bda.delete_blueprint(blueprintArn=arn)
    except Exception as exc:  # noqa: BLE001 - reported
        if _error_code(exc) != "ResourceNotFoundException":
            return str(exc)
    return ""


def delete_owned_projects(
    bda: Any, stack_name: str, projects: List[OwnedProject]
) -> CleanupReport:
    """Delete ``projects`` and the blueprints they associated. Never raises.

    Call it only once the stack is ``DELETE_COMPLETE``. ``projects`` is what
    :func:`read_owned_projects` returned before the delete.
    """
    report = CleanupReport()
    candidates: Dict[str, Set[int]] = {}
    deleted_arns: Set[str] = set()
    for owned in projects:
        try:
            # The sync creates every project in the LIVE stage.
            project = (
                bda.get_data_automation_project(
                    projectArn=owned.arn, projectStage="LIVE"
                ).get("project")
                or {}
            )
        except Exception as exc:  # noqa: BLE001 - reported per project
            if _error_code(exc) == "ResourceNotFoundException":
                continue
            report.findings.append(f"{LABEL} project {owned.name} not read: {exc}")
            continue
        if project.get("projectName") != owned.name:
            report.skipped.append(
                f"{owned.arn}: the service names it {project.get('projectName')!r}, "
                f"not the recorded {owned.name!r}"
            )
            continue
        associated = _associated(project)
        try:
            bda.delete_data_automation_project(projectArn=owned.arn)
            report.projects_deleted.append(owned.name)
        except Exception as exc:  # noqa: BLE001 - reported per project
            if _error_code(exc) != "ResourceNotFoundException":
                report.findings.append(
                    f"{LABEL} project {owned.name} not deleted: {exc}"
                )
                continue
        deleted_arns.add(owned.arn)
        for arn, version in associated:
            versions = candidates.setdefault(arn, set())
            if version and str(version).isdigit():
                versions.add(int(version))

    if candidates:
        try:
            still_used = _associated_elsewhere(bda, deleted_arns)
        except Exception as exc:  # noqa: BLE001 - no blueprint deleted blind
            report.findings.append(
                f"the account's remaining {LABEL} projects could not be listed, so "
                f"none of the {len(candidates)} blueprint(s) the deleted projects "
                f"associated was deleted: {exc}"
            )
            still_used = None
        if still_used is not None:
            for arn, versions in candidates.items():
                _delete_candidate(bda, stack_name, arn, versions, still_used, report)

    for finding in report.findings:
        logger.warning(f"{finding}; the stack itself is deleted")
    if report.projects_deleted or report.blueprints_deleted:
        logger.info(
            f"Deleted {len(report.projects_deleted)} {LABEL} project(s) and "
            f"{len(report.blueprints_deleted)} blueprint(s) of {stack_name}"
        )
    for skipped in report.skipped:
        logger.info(f"Left {LABEL} resource as it is: {skipped}")
    return report


def _delete_candidate(
    bda: Any,
    stack_name: str,
    arn: str,
    versions: Set[int],
    still_used: Set[str],
    report: CleanupReport,
) -> None:
    if AWS_MANAGED_BLUEPRINT_MARKER in arn:
        report.skipped.append(f"{arn}: an AWS-managed blueprint")
        return
    if arn in still_used:
        report.skipped.append(f"{arn}: another project still associates it")
        return
    try:
        name = (bda.get_blueprint(blueprintArn=arn).get("blueprint") or {}).get(
            "blueprintName"
        ) or ""
    except Exception as exc:  # noqa: BLE001 - reported per blueprint
        if _error_code(exc) == "ResourceNotFoundException":
            return
        report.findings.append(f"{LABEL} blueprint {arn} not read: {exc}")
        return
    if not name.startswith(f"{stack_name}-"):
        report.skipped.append(f"{arn}: named {name!r}, not for {stack_name}")
        return
    reason = _delete_blueprint(bda, arn, set(versions))
    if reason:
        report.findings.append(f"{LABEL} blueprint {name} not deleted: {reason}")
    else:
        report.blueprints_deleted.append(name)
