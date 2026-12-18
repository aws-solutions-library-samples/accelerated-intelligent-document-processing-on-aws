# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudFormation custom resource: stack-scoped BDA OCR project.

Provisions a per-stack Bedrock Data Automation *standard-output SYNC* project
used by the ``bda`` OCR backend, created on stack create and deleted on stack
delete. The project name is derived from the stack name so multiple stacks in
one account no longer share/interfere with a single account-global project.

The project configuration logic (standard-output config, jpeg/png->DOCUMENT
modality-routing override, routing-override repair, find/create/delete) is
**duplicated** from ``lib/idp_common_pkg/idp_common/ocr/bda_ocr.py`` rather than
imported, because SAM's makefile builder runs against an isolated copy of this
function's CodeUri and cannot reach ``lib/`` at build time. The library module is the canonical,
unit-tested source; the inlined config/sanitizer helpers must stay behaviorally
identical to it — a drift guard
(``tests/test_index.py::test_inlined_helpers_match_library``) asserts they
produce the same output. If you change one, change the other.

Under the custom-resource contract (``idp_common.cfn.custom_resource``): Create is
adopt-or-create (a project with the fixed per-stack name that already exists, for
example the one the resource this replaces made, is adopted and its routing
repaired); Delete removes the project named in the physical id on a stack delete,
and on a rollback only when this resource's own Create made it, so an adopted project
the rolled-back resource still uses survives; a Delete when an update removed or
replaced the resource removes the project it names (the contract's default), because
the project name follows the stack name and a replacement names a different one.
"""

import logging
import os
import re
import time

import boto3
from botocore.config import Config
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoRegionError,
    UnknownServiceError,
)

from idp_common.cfn import custom_resource
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Suffix appended to the (sanitized) stack name to form the OCR project name.
# BDA project names must match ``^[a-zA-Z0-9-_]+$`` (max 128 chars); underscores
# are allowed, so ``<stackname>_OCR_StdOutput`` is valid.
OCR_PROJECT_NAME_SUFFIX = "_OCR_StdOutput"
_MAX_PROJECT_NAME_LEN = 128


def sanitize_ocr_project_name(stack_name):
    """Build the stack-scoped OCR project name from a stack name.

    Mirrors ``idp_common.ocr.bda_ocr.sanitize_ocr_project_name``.
    """
    sanitized = re.sub(r"[^a-zA-Z0-9-]", "-", stack_name or "")
    sanitized = re.sub(r"-+", "-", sanitized).strip("-")
    max_stack_len = _MAX_PROJECT_NAME_LEN - len(OCR_PROJECT_NAME_SUFFIX)
    sanitized = sanitized[:max_stack_len].strip("-")
    return f"{sanitized}{OCR_PROJECT_NAME_SUFFIX}"


def build_standard_output_config():
    """Standard-output-only configuration for a pure-OCR SYNC project."""
    return {
        "document": {
            "extraction": {
                "granularity": {"types": ["PAGE", "ELEMENT", "WORD", "LINE"]},
                "boundingBox": {"state": "ENABLED"},
            },
            "generativeField": {"state": "DISABLED"},
            "outputFormat": {
                "textFormat": {"types": ["MARKDOWN"]},
                "additionalFileFormat": {"state": "DISABLED"},
            },
        }
    }


def build_override_config():
    """Force jpeg/png inputs to DOCUMENT modality (rendered page images)."""
    return {"modalityRouting": {"jpeg": "DOCUMENT", "png": "DOCUMENT"}}


def _find_project_arn_by_name(client, project_name):
    try:
        paginator = client.get_paginator("list_data_automation_projects")
    except Exception:
        paginator = None

    if paginator is not None:
        for page in paginator.paginate():
            for proj in page.get("projects", []):
                if proj.get("projectName") == project_name:
                    return proj["projectArn"]
        return None

    for proj in client.list_data_automation_projects().get("projects", []):
        if proj.get("projectName") == project_name:
            return proj["projectArn"]
    return None


def _ensure_project_routing_override(client, project_arn):
    """Repair an existing project missing the jpeg/png->DOCUMENT routing."""
    try:
        project = client.get_data_automation_project(projectArn=project_arn)["project"]
    except Exception:
        logger.warning(
            "Could not fetch BDA OCR project %s to verify routing", project_arn
        )
        return

    routing = (project.get("overrideConfiguration") or {}).get("modalityRouting") or {}
    if routing.get("jpeg") == "DOCUMENT" and routing.get("png") == "DOCUMENT":
        return

    logger.info(
        "Updating BDA OCR project %s to add jpeg/png->DOCUMENT routing", project_arn
    )
    client.update_data_automation_project(
        projectArn=project_arn,
        standardOutputConfiguration=build_standard_output_config(),
        overrideConfiguration=build_override_config(),
    )


def find_or_create_ocr_project(client, project_name):
    """Find or create the stack-scoped OCR project; wait for COMPLETED."""
    return find_or_create_ocr_project_adopting(client, project_name)[0]


def find_or_create_ocr_project_adopting(client, project_name):
    """``(project ARN, whether an existing project was adopted)``."""
    existing_arn = _find_project_arn_by_name(client, project_name)
    if existing_arn:
        _ensure_project_routing_override(client, existing_arn)
        logger.info("Reusing BDA OCR project %s", existing_arn)
        return existing_arn, True

    logger.info("Creating BDA OCR project %s", project_name)
    try:
        resp = client.create_data_automation_project(
            projectName=project_name,
            projectDescription="GenAIIDP stack-scoped pure-OCR standard-output project",
            projectStage="LIVE",
            projectType="SYNC",
            standardOutputConfiguration=build_standard_output_config(),
            overrideConfiguration=build_override_config(),
        )
        project_arn = resp["projectArn"]
    except client.exceptions.ConflictException:
        logger.info("BDA OCR project already created concurrently; re-fetching")
        existing_arn = _find_project_arn_by_name(client, project_name)
        if existing_arn:
            _ensure_project_routing_override(client, existing_arn)
            return existing_arn, True
        raise
    except ClientError as e:
        # Scoped deliberately to the CREATE call: this region/partition will not
        # accept the project shape at all, so there is nothing to preserve. A
        # failure anywhere else (notably the update/repair path above) must keep
        # failing the stack rather than degrade — see UnsupportedProjectShape.
        if _is_unsupported_capability_error(e):
            raise UnsupportedProjectShape(str(e)) from e
        raise

    # A freshly created project is IN_PROGRESS until provisioned (~seconds).
    status = None
    for _ in range(60):
        status = client.get_data_automation_project(projectArn=project_arn)["project"][
            "status"
        ]
        if status == "COMPLETED":
            break
        time.sleep(2)
    else:
        logger.warning(
            "BDA OCR project %s not COMPLETED after ~120s (last status: %s)",
            project_arn,
            status,
        )
    return project_arn, False


def delete_ocr_project_by_name(client, project_name):
    """Best-effort delete by name; never raise (stack deletion must not fail).

    Both the lookup and the delete are guarded: a project we can't find or
    reach during teardown (including a region where BDA is unavailable) must
    not block stack deletion.
    """
    try:
        arn = _find_project_arn_by_name(client, project_name)
    except Exception:
        logger.warning(
            "Could not list BDA OCR projects to delete %s; skipping",
            project_name,
            exc_info=True,
        )
        return None
    if not arn:
        logger.info("BDA OCR project %s not found; nothing to delete", project_name)
        return None
    try:
        client.delete_data_automation_project(projectArn=arn)
        logger.info("Deleted BDA OCR project %s", arn)
        return arn
    except Exception:
        logger.warning("Failed to delete BDA OCR project %s", arn, exc_info=True)
        return None


# A VPC with no bedrock-data-automation endpoint and no NAT neither refuses nor
# answers a connection, so botocore's defaults (a 60-second connect timeout,
# retried) outlast the function's own timeout. The function then never answers
# CloudFormation, which waits an hour before failing the stack. A short connect
# timeout and few attempts make that a prompt, explained failure instead.
CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=60,
    retries={"mode": "standard", "max_attempts": 3},
)

#: Appended to a failure the stack can avoid by not creating the project.
SWITCH_HINT = (
    " To deploy without the Bedrock Data Automation OCR project, set the stack"
    " parameter EnableBDAOCRProject to 'false'; the 'bda' OCR backend is then"
    " unavailable in this stack."
)


def failure_reason(exc):
    """The reason a failed create or update reports, with the way out where one
    applies: an endpoint that cannot be reached, or a call that is denied."""
    reason = str(exc)
    if isinstance(exc, ConnectTimeoutError):
        return (
            f"Could not reach Bedrock Data Automation ({reason}). In a VPC, add a "
            "bedrock-data-automation interface endpoint." + SWITCH_HINT
        )
    if isinstance(exc, ClientError) and exc.response.get("Error", {}).get("Code") in (
        "AccessDeniedException",
        "AccessDenied",
    ):
        return reason + SWITCH_HINT
    return reason


# Prefix for the custom resource's physical id; the project name follows it.
_PHYSICAL_ID_PREFIX = "bda-ocr-project/"

# botocore errors that mean "Bedrock Data Automation is not usable in this
# region/partition" rather than a real, fixable failure. Note this is detected
# on the first API *call*, not at client construction: botocore happily builds
# a client (and a synthetic endpoint URL) for a region that has no BDA, and the
# failure only surfaces when the endpoint can't be reached.
_BDA_UNAVAILABLE_ERRORS = (EndpointConnectionError, UnknownServiceError, NoRegionError)

# A reachable BDA endpoint can still refuse to CREATE this project shape. The
# project is a SYNC project whose standardOutputConfiguration carries a
# ``document`` block; GovCloud accepts BDA projects but not that combination:
#
#   ValidationException: Sync project does not support video/audio/document
#   modality in Standard Output Configuration
#
# That is a capability gap, not a fixable misconfiguration, so it is treated
# exactly like "BDA unavailable here" — SUCCESS with an empty ProjectArn —
# rather than failing the nested stack and rolling back a whole deployment that
# may not even use the ``bda`` OCR backend.
#
# SCOPE. The template's ShouldCreateBDAOCRProject condition gates this Lambda
# itself to the ``aws`` partition, so this path can only ever run in a
# COMMERCIAL region — it does not, and cannot, act as a fallback for GovCloud.
# What it covers is a commercial region where BDA is reachable but rejects the
# project shape.
#
# Because commercial is also where a rejection most likely means WE broke the
# project config (rather than the region lacking a capability), the tolerance is
# doubly narrowed:
#   1. It is raised only from the create_data_automation_project call site — not
#      from the update/repair path, where degrading would replace a working
#      project's ARN with "" and silently break a stack that was fine.
#   2. BOTH a "not supported" phrase AND a marker naming the unsupported
#      *capability* must appear, so an ordinary validation error (e.g. a
#      malformed project name) still fails the stack loudly.
_UNSUPPORTED_PHRASES = ("does not support", "is not supported", "not supported")
_UNSUPPORTED_CAPABILITY_MARKERS = (
    "modality",
    "standard output configuration",
    "standardoutputconfiguration",
    "sync project",
    "projecttype",
)


class UnsupportedProjectShape(Exception):
    """BDA refused to create this project shape in this region/partition.

    Raised only from the create call site (see ``_UNSUPPORTED_PHRASES``) so the
    degrade-to-empty-ARN path cannot be reached by a failure on the
    update/repair path, where an empty ARN would clobber a working project.
    """


def _is_unsupported_capability_error(exc):
    """True if exc is a BDA ValidationException about an unsupported capability.

    Matches the GovCloud refusal of a SYNC project carrying a ``document``
    standard-output block (see ``_UNSUPPORTED_CAPABILITY_MARKERS``). Returns
    False for every other ValidationException so genuine misconfiguration still
    fails the stack.
    """
    if not isinstance(exc, ClientError):
        return False
    error = exc.response.get("Error", {}) if isinstance(exc.response, dict) else {}
    if error.get("Code") != "ValidationException":
        return False
    message = str(error.get("Message", "")).lower()
    return any(p in message for p in _UNSUPPORTED_PHRASES) and any(
        m in message for m in _UNSUPPORTED_CAPABILITY_MARKERS
    )


def _delete_project_name(request):
    """Resolve the project name to delete from the resource's physical id.

    On a Delete (including the one after a rename-triggered replacement), the
    physical id identifies the resource that is actually going away, which may carry
    the *old* name. Prefer it over recomputing from StackName so a rename deletes the
    old project, not the new one. Falls back to StackName if the physical id isn't in
    the expected form (e.g. a legacy resource).
    """
    if request.physical_id.startswith(_PHYSICAL_ID_PREFIX):
        return request.physical_id[len(_PHYSICAL_ID_PREFIX) :]
    stack_name = request.properties.get("StackName") or os.environ.get("STACK_NAME", "")
    return sanitize_ocr_project_name(stack_name)


def _project_name(request):
    stack_name = request.properties.get("StackName") or os.environ.get("STACK_NAME", "")
    return sanitize_ocr_project_name(stack_name)


def _client():
    return boto3.client("bedrock-data-automation", config=CLIENT_CONFIG)


def _ensure(request):
    """``(ProjectArn, adopted)``, degrading to an empty ARN where BDA cannot host it."""
    try:
        return find_or_create_ocr_project_adopting(_client(), _project_name(request))
    except _BDA_UNAVAILABLE_ERRORS:
        # Bedrock Data Automation is unavailable in this region/partition (e.g.
        # some GovCloud regions). Degrade gracefully so Textract-only stacks
        # still deploy; the OCR service errors only if the 'bda' backend is
        # actually selected here.
        logger.warning(
            "Bedrock Data Automation unavailable in this region; "
            "returning empty ProjectArn",
            exc_info=True,
        )
        return "", False
    except UnsupportedProjectShape as e:
        # BDA is reachable but will not create this project shape here. Same
        # graceful degradation as "BDA unavailable". Logged at ERROR, not
        # WARNING: this can only fire in the commercial partition (the resource
        # is gated to `aws`), where the likeliest cause is a regression in the
        # project config rather than a regional capability gap — so it must be
        # visible even though the deploy is allowed to succeed. Known, expected
        # exception: ca-central-1, where BDA's synchronous API rejects the SYNC
        # document project, so Canada stacks log this line by design (see
        # docs/canada-region-model-support.md).
        logger.error(
            "Bedrock Data Automation rejected the stack-scoped OCR project as "
            "unsupported in this region (%s); returning empty ProjectArn. The "
            "'bda' OCR backend will be unavailable in this stack.",
            e,
            exc_info=True,
        )
        return "", False
    except Exception as e:
        logger.error("Error managing BDA OCR project: %s", e, exc_info=True)
        # A real create/update failure: fail the stack op with a clear reason.
        raise custom_resource.CustomResourceError(failure_reason(e)) from e


def create_project(request):
    """Adopt the fixed-name project when it exists, else create it."""
    arn, adopted = _ensure(request)
    return custom_resource.Created(
        physical_id=f"{_PHYSICAL_ID_PREFIX}{_project_name(request)}",
        data={"ProjectArn": arn},
        adopted=adopted,
    )


def update_project(request):
    """Find or create again; a changed project name is a replacement, which
    CloudFormation follows with a Delete of the old name's physical id."""
    arn, adopted = _ensure(request)
    wanted = f"{_PHYSICAL_ID_PREFIX}{_project_name(request)}"
    if request.physical_id == wanted:
        return custom_resource.Updated(data={"ProjectArn": arn})
    return custom_resource.Updated(
        data={"ProjectArn": arn},
        physical_id=custom_resource.physical_id_with(wanted, adopted=adopted),
    )


def delete_project(request):
    """Delete the project the physical id names; never fails (best effort, and a
    project that could never be created never needs deleting)."""
    name = _delete_project_name(request)
    try:
        client = _client()
    except _BDA_UNAVAILABLE_ERRORS:
        logger.warning("Bedrock Data Automation unavailable; nothing to delete")
        return "Bedrock Data Automation unavailable; nothing deleted"
    arn = delete_ocr_project_by_name(client, name)
    return f"deleted {arn}" if arn else f"no project {name} deleted"


def handler(event, context):
    logger.info("Event received: %s", sanitize_event_for_logging(event))
    return custom_resource.run(
        event,
        context,
        create=create_project,
        update=update_project,
        destroy=delete_project,
    )
