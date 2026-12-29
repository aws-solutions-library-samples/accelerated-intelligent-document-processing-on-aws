# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Extensions on a Terraform host: the generated configuration.

Serves three admin-only fields, on a host deployed with Terraform only
(``ExtensionTerraformFunction``, condition ``IsTerraformHost``):

``getExtensionTerraformConfiguration(featureId, action)``
    The Terraform root configuration and commands that install, update or
    uninstall the extension from the customer's own pipeline or command line.
    Nothing is applied.
``startExtensionTerraformRun`` and ``getExtensionTerraformRun``
    Refused with :data:`RUNNER_REMOVED`. They started and read the extension
    Terraform runner, an ECS task that was removed in 0.7.1. They stay, with the
    same authorization, so a caller gets that reason rather than an unknown field.

What a caller controls is the extension id and the action, nothing else. The
module is the one this host's catalog names, read only from where this release
publishes extensions (or a marketplace extension's seller bucket) and checked
against its sha256 (``IDPClient.terraform.host_extension_module``). The values
the module is given are the host's (``MainStackName``, ``FeatureBucket`` and its
permissions boundary).

On a host that had the runner, ``STATE_BUCKET`` names the bucket the runner kept
each extension's state in, and the configuration keeps using it: its backend,
the ``idp:extension-runner`` tag and the ``--terraform-state runner`` command, so
an extension the runner installed is updated or uninstalled in that state rather
than in a new, empty one beside resources that already exist.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict

import boto3
from botocore.exceptions import ClientError

from idp_common.cognito_groups import groups_from_claim
from idp_common.utils.log_sanitizer import sanitize_event_for_logging
from idp_sdk import IDPClient
from idp_sdk.exceptions import IDPError

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "WARN"))

_MAIN_STACK_NAME = os.environ.get("MAIN_STACK_NAME", "")
_ADMIN_GROUP = os.environ.get("ADMIN_GROUP", "Admin")
_HOST_DEPLOYMENT_TOOL = os.environ.get("HOST_DEPLOYMENT_TOOL", "cloudformation")
_CONFIGURATION_BUCKET = os.environ.get("CONFIGURATION_BUCKET", "")
_CATALOG_KEY = os.environ.get("CATALOG_KEY", "config_library/catalog.json")
_ARTIFACT_BUCKET = os.environ.get("ARTIFACT_BUCKET", "")
_ARTIFACT_PREFIX = os.environ.get("ARTIFACT_PREFIX", "")
# The boundary the configuration gives every role: on a host that had the runner,
# the one the runner put on every role it created (the host's
# PermissionsBoundaryArn, else its ExtensionRoleBoundaryPolicy).
_PERMISSIONS_BOUNDARY_ARN = os.environ.get("PERMISSIONS_BOUNDARY_ARN", "")
# The runner's state bucket, on a host that had the runner; empty otherwise.
_STATE_BUCKET = os.environ.get("STATE_BUCKET", "")
_STATE_KMS_KEY_ARN = os.environ.get("STATE_KMS_KEY_ARN", "")
# The host value LoggingBucketName: where a module's custom-resource bridge bucket
# logs its access.
_LOGGING_BUCKET_NAME = os.environ.get("LOGGING_BUCKET_NAME", "")
_REGION = os.environ.get("AWS_REGION", "us-east-1")

#: The answer to the runner's two fields.
RUNNER_REMOVED = (
    "The extension Terraform runner was removed in 0.7.1; run the commands shown "
    "on the extension's page."
)
#: The fields that started and read the runner.
RUNNER_FIELDS = ("startExtensionTerraformRun", "getExtensionTerraformRun")

_s3 = boto3.client("s3")
_terraform = IDPClient(region=_REGION).terraform


class AuthorizationError(Exception):
    """A caller outside the admin group (the dispatcher answers 403)."""


class ResourceNotFound(Exception):
    """No such extension in the catalog (404). Named for the dispatcher, which
    matches the class name across the invoke boundary."""


class ReportedServerError(Exception):
    """A fault described for the caller (500, message kept)."""


# --------------------------------------------------------------------- helpers
def _assert_admin(event: Dict[str, Any]) -> str:
    claims = (event.get("identity") or {}).get("claims") or {}
    groups = groups_from_claim(claims.get("cognito:groups"))
    if _ADMIN_GROUP not in groups:
        raise AuthorizationError(
            f"{(event.get('info') or {}).get('fieldName')} requires membership in "
            f"group {_ADMIN_GROUP!r}"
        )
    return str(claims.get("email") or claims.get("cognito:username") or "unknown-admin")


def _catalog_entry(feature_id: str) -> Dict[str, Any]:
    try:
        body = _s3.get_object(Bucket=_CONFIGURATION_BUCKET, Key=_CATALOG_KEY)["Body"]
        catalog = json.loads(body.read())
    except (ClientError, ValueError) as exc:
        raise ReportedServerError(
            f"cannot read this deployment's extension catalog: {exc}"
        ) from None
    for entry in catalog.get("features") or []:
        if isinstance(entry, dict) and entry.get("featureId") == feature_id:
            return entry
    raise ResourceNotFound(
        f"No feature {feature_id!r} in this deployment's extension catalog."
    )


def _module(feature_id: str) -> Any:
    entry = _catalog_entry(feature_id)
    try:
        return _terraform.host_extension_module(
            entry,
            artifact_bucket=_ARTIFACT_BUCKET,
            artifact_prefix=_ARTIFACT_PREFIX,
            s3_client=_s3,
        )
    except IDPError as exc:
        # The extension exists but cannot be installed this way: a client error.
        raise ValueError(str(exc)) from None


# --------------------------------------------------------------------- fields
def get_configuration(args: Dict[str, Any]) -> Dict[str, Any]:
    feature_id = args.get("featureId")
    _terraform.host_extension_names(_MAIN_STACK_NAME, feature_id)
    action = _terraform.check_host_extension_action(args.get("action"))
    module = _module(feature_id)
    generated = _terraform.host_extension_configuration(
        module,
        action=action,
        host=_MAIN_STACK_NAME,
        permissions_boundary_arn=_PERMISSIONS_BOUNDARY_ARN or None,
        # The runner's state location whenever the host keeps it, so the
        # configuration and idp-feature-cli share one state per extension with
        # what the runner installed.
        runner_state_bucket=_STATE_BUCKET or None,
        runner_state_kms_key_id=_STATE_KMS_KEY_ARN or None,
        access_log_bucket=_LOGGING_BUCKET_NAME or None,
    )
    return {
        "featureId": feature_id,
        "action": action,
        "deploymentTool": _HOST_DEPLOYMENT_TOOL,
        # The runner was removed in 0.7.1; both fields stay in the schema for
        # one release.
        "runnerEnabled": False,
        "version": module.version,
        "stackName": generated["stackName"],
        "moduleUrl": module.module_url,
        "moduleSha256": module.sha256,
        "files": generated["files"],
        "commands": generated["commands"],
        "backendNote": generated["backendNote"],
        "cliCommand": generated["cliCommand"],
        "activeRun": None,
    }


def handler(event: Dict[str, Any], context: Any) -> Any:
    logger.info("extension terraform event: %s", sanitize_event_for_logging(event))
    if not _MAIN_STACK_NAME:
        raise RuntimeError("MAIN_STACK_NAME env var is not configured")
    _assert_admin(event)
    field = (event.get("info") or {}).get("fieldName")
    args = event.get("arguments") or {}
    if field in RUNNER_FIELDS:
        raise ValueError(RUNNER_REMOVED)
    if _HOST_DEPLOYMENT_TOOL != "terraform":
        raise ValueError(
            "This host was deployed with CloudFormation; install extensions with "
            "getFeatureLaunchUrl."
        )
    if field == "getExtensionTerraformConfiguration":
        return get_configuration(args)
    raise ValueError(f"unknown field {field!r}")
