# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Delete the Amazon Textract Insights projects and blueprints a stack created.

A configuration profile in Blueprint mode with ``blueprint_service:
textract-insights`` gets a Textract Insights project from the blueprint sync
(``idp_common.blueprints.service``), named ``<stack>-<version>``, and one
blueprint per document class, named ``<stack>-<class>-<hash>``, pinned at a
version in that project. The sync records each project in the stack's
configuration table under ``TextractInsightsProject#<version>``. None of this is
a CloudFormation resource, so deleting the stack left all of it behind, and the
blueprints count against the account's blueprint quota (#2978).

The work is split around the stack delete. :func:`read_owned_projects` runs
before it, while the configuration table still answers, and only reads.
:func:`delete_owned_projects` runs after the stack has reached
``DELETE_COMPLETE``, so a delete that fails or is rolled back removes nothing a
surviving stack still uses.

Nothing is deleted that cannot be tied to the stack:

* a project only when the stack's configuration table recorded it, its recorded
  name carries the stack's prefix, and the service still reports it under that
  name;
* a blueprint only when one of those projects pinned it, its name carries the
  stack's prefix, and no project left in the account still pins it.

Each blueprint's versions are deleted before the blueprint, because Textract
refuses to delete a blueprint that still has one. Both functions never raise:
whatever they cannot do is logged and returned as a finding, because the stack
delete has already happened or is about to, and a cleanup failure must not turn
it into an error.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

#: The configuration-table row family the blueprint sync records its projects
#: under (``BlueprintService._tracking_prefix``).
PROJECT_ROW_PREFIX = "TextractInsightsProject#"

#: The logical id of the stack's configuration table in ``template.yaml``.
CONFIGURATION_TABLE_LOGICAL_ID = "ConfigurationTable"

#: The most versions tried for one blueprint before the blueprint itself. The
#: sync versions a blueprint once per changed sync, so a handful is normal; the
#: bound only keeps a service that never answers ResourceNotFound from looping.
BLUEPRINT_VERSION_LIMIT = 50


@dataclass
class OwnedProject:
    """A project the stack's configuration table records as the stack's own."""

    arn: str
    name: str
    row: str


@dataclass
class CleanupReport:
    """What :func:`delete_owned_projects` did, for logging and for the caller."""

    projects_deleted: List[str] = field(default_factory=list)
    blueprints_deleted: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    findings: List[str] = field(default_factory=list)


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str(response.get("Error", {}).get("Code", ""))


def _configuration_table_name(cfn: Any, stack_name: str) -> Optional[str]:
    paginator = cfn.get_paginator("list_stack_resources")
    for page in paginator.paginate(StackName=stack_name):
        for res in page.get("StackResourceSummaries", []):
            if (
                res.get("LogicalResourceId") == CONFIGURATION_TABLE_LOGICAL_ID
                and res.get("ResourceType") == "AWS::DynamoDB::Table"
            ):
                return res.get("PhysicalResourceId") or None
    return None


def read_owned_projects(
    cfn: Any, dynamodb_client: Callable[[], Any], stack_name: str
) -> Tuple[List[OwnedProject], List[str]]:
    """The Textract Insights projects ``stack_name``'s configuration table records.

    Call it before the stack delete. ``dynamodb_client`` builds a DynamoDB
    client, called only when the stack has a configuration table. Returns
    ``(projects, findings)``; a row whose name does not carry the stack's prefix
    is left out and reported. Never raises.
    """
    return read_recorded_projects(
        cfn, dynamodb_client, stack_name, PROJECT_ROW_PREFIX, "Textract Insights"
    )


def read_recorded_projects(
    cfn: Any,
    dynamodb_client: Callable[[], Any],
    stack_name: str,
    row_prefix: str,
    label: str,
) -> Tuple[List[OwnedProject], List[str]]:
    """The projects ``stack_name``'s configuration table records under
    ``row_prefix`` (``TextractInsightsProject#`` or ``BdaProject#``), for the
    service ``label`` names in findings. See :func:`read_owned_projects`."""
    findings: List[str] = []
    try:
        table = _configuration_table_name(cfn, stack_name)
    except Exception as exc:  # noqa: BLE001 - reported; the delete goes ahead
        findings.append(
            f"{label} projects of {stack_name} not read (stack "
            f"resources not listed): {exc}"
        )
        return [], findings
    if not table:
        return [], findings
    owned: List[OwnedProject] = []
    try:
        paginator = dynamodb_client().get_paginator("scan")
        pages = paginator.paginate(
            TableName=table,
            FilterExpression="begins_with(#k, :p)",
            ExpressionAttributeNames={"#k": "Configuration"},
            ExpressionAttributeValues={":p": {"S": row_prefix}},
            ProjectionExpression="#k, ProjectArn, ProjectName",
            ConsistentRead=True,
        )
        for page in pages:
            for item in page.get("Items", []):
                row = (item.get("Configuration") or {}).get("S", "")
                arn = (item.get("ProjectArn") or {}).get("S", "")
                name = (item.get("ProjectName") or {}).get("S", "")
                if not row.startswith(row_prefix) or not arn:
                    continue
                if not name.startswith(f"{stack_name}-"):
                    findings.append(
                        f"{label} project {arn} recorded in {row} is not "
                        f"named for {stack_name}, so it is left as it is"
                    )
                    continue
                owned.append(OwnedProject(arn=arn, name=name, row=row))
    except Exception as exc:  # noqa: BLE001 - reported; the delete goes ahead
        findings.append(
            f"{label} projects of {stack_name} not read from {table}: {exc}"
        )
        return [], findings
    return owned, findings


def _pinned_blueprints(project: Dict[str, Any]) -> List[Tuple[str, Optional[str]]]:
    custom = project.get("CustomConfiguration") or {}
    pinned = []
    for item in custom.get("Blueprints") or []:
        arn = item.get("BlueprintArn")
        if arn:
            pinned.append((arn, item.get("BlueprintVersion")))
    return pinned


def _list_all(call: Any, key: str, **kwargs: Any) -> List[Dict[str, Any]]:
    """Every item of a NextToken-paginated Textract Insights list call."""
    found: List[Dict[str, Any]] = []
    token = None
    while True:
        args = dict(kwargs, MaxResults=100)
        if token:
            args["NextToken"] = token
        page = call(**args)
        found.extend(page.get(key) or [])
        token = page.get("NextToken")
        if not token:
            return found


def _pinned_elsewhere(textract: Any, deleted: Set[str]) -> Set[str]:
    """Every blueprint ARN a project still in the account pins. Raises.

    ``deleted`` are the projects this run has just deleted, left out even if the
    listing still reports one for a moment after its delete."""
    pinned: Set[str] = set()
    for summary in _list_all(textract.list_projects, "Projects"):
        arn = summary.get("ProjectArn")
        if not arn or arn in deleted:
            continue
        try:
            project = textract.get_project(ProjectArn=arn)
        except Exception as exc:
            if _error_code(exc) == "ResourceNotFoundException":
                continue
            raise
        pinned.update(bp for bp, _v in _pinned_blueprints(project))
    return pinned


def _delete_blueprint(textract: Any, arn: str, known_versions: Set[int]) -> str:
    """Delete a blueprint's versions, then the blueprint. Returns "" or a reason."""
    try:
        latest = textract.get_blueprint(BlueprintArn=arn).get("BlueprintVersion")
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
            textract.delete_blueprint(BlueprintArn=arn, BlueprintVersion=str(version))
        except Exception as exc:  # noqa: BLE001 - a missing version is expected
            if _error_code(exc) != "ResourceNotFoundException":
                return f"version {version} not deleted: {exc}"
    try:
        textract.delete_blueprint(BlueprintArn=arn)
    except Exception as exc:  # noqa: BLE001 - reported
        if _error_code(exc) != "ResourceNotFoundException":
            return str(exc)
    return ""


def delete_owned_projects(
    textract: Any, stack_name: str, projects: List[OwnedProject]
) -> CleanupReport:
    """Delete ``projects`` and the blueprints they pinned. Never raises.

    Call it only once the stack is ``DELETE_COMPLETE``. ``projects`` is what
    :func:`read_owned_projects` returned before the delete.
    """
    report = CleanupReport()
    # blueprint arn -> versions the deleted projects pinned
    candidates: Dict[str, Set[int]] = {}
    deleted_arns: Set[str] = set()
    for owned in projects:
        try:
            project = textract.get_project(ProjectArn=owned.arn)
        except Exception as exc:  # noqa: BLE001 - reported per project
            if _error_code(exc) == "ResourceNotFoundException":
                continue
            report.findings.append(
                f"Textract Insights project {owned.name} not read: {exc}"
            )
            continue
        if project.get("ProjectName") != owned.name:
            report.skipped.append(
                f"{owned.arn}: the service names it {project.get('ProjectName')!r}, "
                f"not the recorded {owned.name!r}"
            )
            continue
        pinned = _pinned_blueprints(project)
        try:
            textract.delete_project(ProjectArn=owned.arn)
            report.projects_deleted.append(owned.name)
        except Exception as exc:  # noqa: BLE001 - reported per project
            if _error_code(exc) != "ResourceNotFoundException":
                report.findings.append(
                    f"Textract Insights project {owned.name} not deleted: {exc}"
                )
                continue
            # Gone between the read and the delete: its blueprints are still
            # candidates, but it is not counted as deleted by this run.
        deleted_arns.add(owned.arn)
        for arn, version in pinned:
            versions = candidates.setdefault(arn, set())
            if version and str(version).isdigit():
                versions.add(int(version))

    if candidates:
        try:
            still_pinned = _pinned_elsewhere(textract, deleted_arns)
        except Exception as exc:  # noqa: BLE001 - no blueprint deleted blind
            report.findings.append(
                "the account's remaining Textract Insights projects could not be "
                f"listed, so none of the {len(candidates)} blueprint(s) the deleted "
                f"projects pinned was deleted: {exc}"
            )
            still_pinned = None
        if still_pinned is not None:
            for arn, versions in candidates.items():
                _delete_candidate(
                    textract, stack_name, arn, versions, still_pinned, report
                )

    for finding in report.findings:
        logger.warning(f"{finding}; the stack itself is deleted")
    if report.projects_deleted or report.blueprints_deleted:
        logger.info(
            f"Deleted {len(report.projects_deleted)} Textract Insights project(s) "
            f"and {len(report.blueprints_deleted)} blueprint(s) of {stack_name}"
        )
    for skipped in report.skipped:
        logger.info(f"Left Textract Insights resource as it is: {skipped}")
    return report


def _delete_candidate(
    textract: Any,
    stack_name: str,
    arn: str,
    versions: Set[int],
    still_pinned: Set[str],
    report: CleanupReport,
) -> None:
    if arn in still_pinned:
        report.skipped.append(f"{arn}: another project still pins it")
        return
    try:
        name = textract.get_blueprint(BlueprintArn=arn).get("BlueprintName") or ""
    except Exception as exc:  # noqa: BLE001 - reported per blueprint
        if _error_code(exc) == "ResourceNotFoundException":
            return
        report.findings.append(f"Textract Insights blueprint {arn} not read: {exc}")
        return
    if not name.startswith(f"{stack_name}-"):
        report.skipped.append(f"{arn}: named {name!r}, not for {stack_name}")
        return
    reason = _delete_blueprint(textract, arn, set(versions))
    if reason:
        report.findings.append(
            f"Textract Insights blueprint {name} not deleted: {reason}"
        )
    else:
        report.blueprints_deleted.append(name)
