# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""AppSync Mutation resolver for registerFeature / unregisterFeature.

Called by a feature stack's `RegisterFeature` custom resource during stack create
(`registerFeature`) and stack delete (`unregisterFeature`). Authenticated via
@aws_iam — the feature stack's custom-resource Lambda role must be granted
`appsync:GraphQL` on the main stack's API.

A `registerFeature` call is idempotent: if the featureId already exists, the row
is overwritten with the new values. This lets feature stacks safely replay the CR
(e.g. during Update) and makes upgrading a feature to a newer version a simple
overwrite.

A `registerFeature` payload may carry `workflowServicePrincipals`, a map from IAM role
ARN to the Workflow API service roles that role needs (docs/workflows-api.md, "Who the
caller is"). It is validated in full, and any failure rejects the whole registration
with a ValueError naming the reason; nothing is dropped silently:

* each key is a plain IAM role ARN in this function's own account (no wildcard, no
  assumed-role session ARN);
* each value is a non-empty list of distinct service roles;
* each role belongs to the registering deployment. For a CloudFormation install it is
  an `AWS::IAM::Role` resource of the registering stack (`stackId`), checked with
  `cloudformation:ListStackResources`, where a role's physical id is its name; a role
  in a nested stack of the feature stack is not found. A Terraform install has no
  stack: the custom-resource bridge sends `arn:...:stack/<name>/terraform`, which
  names none. On a Terraform host (`HOST_DEPLOYMENT_TOOL=terraform`) such a
  registration must come from the deployment named `<MainStackName>-feature-<featureId>`,
  and each role must have the name that deployment's Terraform module generates for a
  role of its own top-level template (`_terraform_role_check`). On a
  CloudFormation host a `/terraform` registration that nominates roles is rejected,
  because every install route that host supports can be held to the stack check;
* the service roles requested are within the set the extension's catalog entry
  declares (`workflowServiceRoles` in `catalog.json`, read as `listCatalogFeatures`
  reads it). With that list the registration is stored `approved`; with no catalog
  entry, or one without the list (an install from source), it is stored `pending`
  until an Admin calls `approveFeatureServiceRoles` on the Workflow API.

A re-registration whose map is the same as, or narrower than, the stored one keeps its
status and approval; one that adds a principal or a role goes back to `pending` unless
the catalog declares it. `unregisterFeature` deletes the row, and the registration with
it; the Workflow API stops admitting the role within its 60-second cache bound.

An `unregisterFeature` call that names a `featureVersion` older than the row's
`installedVersion` is a stale removal from an upgrade's replaced release: it is
acknowledged and nothing is deleted (feature_version_guard.py, and `_unregister`).

Environment:
    INSTALLED_FEATURES_TABLE   DynamoDB table name
    CONFIGURATION_BUCKET       The stack's ConfigurationBucket (catalog.json lives here)
    CATALOG_KEY                Key of the catalog manifest (default config_library/catalog.json)
    HOST_DEPLOYMENT_TOOL       What deployed the host: cloudformation (default) or
                               terraform, which only the host's Terraform module sets
    MAIN_STACK_NAME            The host's name, which names a Terraform install's
                               deployment (<MainStackName>-feature-<featureId>)
    LOG_LEVEL                  Logging level (default INFO)
"""

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from feature_version_guard import is_stale_removal, requested_version
from log_sanitizer import sanitize_event_for_logging

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "WARN"))

_INSTALLED_FEATURES_TABLE = os.environ.get("INSTALLED_FEATURES_TABLE", "")
_CONFIGURATION_BUCKET = os.environ.get("CONFIGURATION_BUCKET", "")
_CATALOG_KEY = os.environ.get("CATALOG_KEY", "config_library/catalog.json")
_HOST_DEPLOYMENT_TOOL = os.environ.get("HOST_DEPLOYMENT_TOOL", "cloudformation")
_MAIN_STACK_NAME = os.environ.get("MAIN_STACK_NAME", "")

_dynamodb = boto3.resource("dynamodb")
_s3 = boto3.client("s3")
_cloudformation = boto3.client("cloudformation")

# Mirrors SERVICE_ROLES in idp_common.workflows.api; this function ships without the
# idp_common layer, so the four names and the role ARN shape are restated here.
_SERVICE_ROLES = ("case-starter", "designer", "policy-librarian", "verdict-confirmer")
_ROLE_ARN = re.compile(
    r"^arn:(aws[a-z-]*):iam::(\d{12}):role/((?:[\w+=,.@-]+/)*)([\w+=,.@-]{1,64})$"
)
_APPROVED, _PENDING = "approved", "pending"
#: The stack id the Terraform custom-resource bridge sends (terraform/bridge/index.py),
#: which names no stack: idp_common.cfn.custom_resource.TERRAFORM_STACK_ID_SUFFIX.
_TERRAFORM_STACK_ID_SUFFIX = "/terraform"
_TERRAFORM_STACK_ID = re.compile(
    r"^arn:(aws[a-z-]*):cloudformation:([a-z0-9-]+):(\d{12}):"
    r"stack/([A-Za-z][A-Za-z0-9-]{0,127})/terraform$"
)
#: The two role names the translator generates: (longest `<head>`, pattern).
_GENERATED_ROLE_NAME_FORMS = (
    (55, re.compile(r"^(?P<head>.+)-(?P<hash>[0-9a-f]{8})$")),
    (44, re.compile(r"^(?P<head>.+)-(?P<hash>[0-9a-f]{8})-\d{10}$")),
)
_LOGICAL_ID = re.compile(r"^[A-Za-z0-9]+$")

# Required top-level fields on the `input` payload.
_REQUIRED_FIELDS = (
    "featureId",
    "displayName",
    "installedVersion",
    "stackName",
    "stackId",
    "stackRegion",
    "uiBundlePath",
)

# Optional fields that will be copied through if present.
_OPTIONAL_FIELDS = (
    "featureApiEndpoint",
    "generationQueueArn",
    "iconUrl",
    "installedBy",
    # Marketplace identity, baked from the feature manifest at publish time and
    # persisted here so the host's subscribe/entitlement resolvers can read the
    # product code straight from the install row — no per-host configuration.
    "productCode",
    "marketplaceListingUrl",
    # Which authority the EXTENSION ITSELF enforces its subscription against
    # ("none" | "simulated" | "marketplace-live"), baked from the manifest the
    # same way. This is what makes the host's catalog entry verifiable rather
    # than aspirational: checkFeatureEntitlement prefers this value, so the host
    # checks the authority the extension actually honours, and reports a mismatch
    # when the catalog disagrees. Absent for anything installed before this
    # existed — the resolver falls back to the catalog, then the stack setting.
    "licenseMode",
)

#: A host value name (idp_feature_sdk.host_values.HOST_VALUE_NAMES); this function
#: ships without that package, so only the shape is checked. Membership is not:
#: a name this host does not publish already failed the extension's deployment.
_HOST_VALUE_NAME = re.compile(r"^[A-Za-z0-9]{1,64}$")
_MAX_HOST_VALUES = 64
_ARTIFACT_FIELD = re.compile(r"^[A-Za-z0-9._/+=@-]{1,1024}$")
#: The tools an extension is installed with (idp_common.cfn.registration.artifact).
_DEPLOYERS = ("cloudformation", "terraform")
#: What DescribeStacks returns in place of a NoEcho parameter's value.
_NO_ECHO = "****"
_PARAMETER_KEY = re.compile(r"^[A-Za-z0-9]{1,255}$")
#: CloudFormation's limits on a template's parameters and on one parameter's value
#: (4,096 bytes). Those two alone allow about 800 KB, twice DynamoDB's 400 KB item,
#: so the recorded values are also bounded in total.
_MAX_PARAMETERS = 200
_MAX_PARAMETER_VALUE = 4096
_MAX_PARAMETER_TOTAL = 64 * 1024


def _host_value_fields(payload: Dict[str, Any]) -> Dict[str, Any]:
    """`hostValues`: the host values the extension reads, recorded so the host can
    tell which installed extensions a change to one would affect. Absent from an
    extension published before 0.7.0, which is recorded as not having said."""
    raw = payload.get("hostValues")
    if raw is None:
        return {}
    if not isinstance(raw, list) or len(raw) > _MAX_HOST_VALUES:
        raise ValueError(
            f"hostValues must be a list of at most {_MAX_HOST_VALUES} host value names"
        )
    bad = [v for v in raw if not (isinstance(v, str) and _HOST_VALUE_NAME.match(v))]
    if bad:
        raise ValueError(f"hostValues holds names that are not host value names: {bad}")
    return {"hostValues": sorted(set(raw))} if raw else {}


def _parameters(raw: Any) -> Dict[str, Any]:
    """The stack parameters the extension read from its own stack
    (idp_common.cfn.registration.stack_parameters), validated by shape."""
    if not isinstance(raw, dict):
        raise ValueError("artifact.parameters must be a map of values and noEcho")
    values = raw.get("values") or {}
    no_echo = raw.get("noEcho") or []
    if not isinstance(values, dict) or not all(
        isinstance(k, str) and _PARAMETER_KEY.match(k) and isinstance(v, str)
        for k, v in values.items()
    ):
        raise ValueError(
            "artifact.parameters.values must map parameter keys to strings"
        )
    if not isinstance(no_echo, list) or not all(
        isinstance(k, str) and _PARAMETER_KEY.match(k) for k in no_echo
    ):
        raise ValueError("artifact.parameters.noEcho must list parameter keys")
    # Values the extension left out of the record to keep it within the bound
    # below (idp_common.cfn.registration), by key. Recorded so that a consumer
    # applying the stack again from this record can refuse rather than let the
    # template's default stand in for a value it does not have.
    omitted = raw.get("omitted") or []
    if not isinstance(omitted, list) or not all(
        isinstance(k, str) and _PARAMETER_KEY.match(k) for k in omitted
    ):
        raise ValueError("artifact.parameters.omitted must list parameter keys")
    both = sorted(set(omitted) & set(values))
    if both:
        raise ValueError(
            f"artifact.parameters lists {both} as omitted and records a value for it"
        )
    if len(values) + len(no_echo) + len(omitted) > _MAX_PARAMETERS:
        raise ValueError(f"artifact.parameters holds more than {_MAX_PARAMETERS} keys")
    long_values = sorted(k for k, v in values.items() if len(v) > _MAX_PARAMETER_VALUE)
    if long_values:
        raise ValueError(
            f"artifact.parameters.values holds values longer than "
            f"{_MAX_PARAMETER_VALUE} characters for {long_values}"
        )
    total = sum(len(k) + len(v) for k, v in values.items())
    if total > _MAX_PARAMETER_TOTAL:
        raise ValueError(
            f"artifact.parameters.values holds {total} characters; at most "
            f"{_MAX_PARAMETER_TOTAL} are recorded"
        )
    leaked = sorted(k for k, v in values.items() if v == _NO_ECHO)
    if leaked:
        raise ValueError(f"artifact.parameters.values holds masked values for {leaked}")
    record: Dict[str, Any] = {"values": dict(values), "noEcho": sorted(set(no_echo))}
    if omitted:
        record["omitted"] = sorted(set(omitted))
    return record


def _artifact_fields(payload: Dict[str, Any]) -> Dict[str, Any]:
    """`artifact`: where the extension was installed from, for an installer that
    re-applies it after a host update. The template at `<prefix>/template.yaml` is
    version-free, so `version` records which release was installed, and
    `parameters` the values the stack was deployed with (a NoEcho one by key only).
    """
    raw = payload.get("artifact")
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("artifact must be a map of bucket, prefix and version")
    artifact: Dict[str, Any] = {}
    for key in ("bucket", "prefix", "version"):
        value = raw.get(key)
        if not (isinstance(value, str) and _ARTIFACT_FIELD.match(value)):
            raise ValueError(f"artifact.{key} is missing or not a plain S3 name")
        artifact[key] = value
    artifact["templateKey"] = f"{artifact['prefix'].rstrip('/')}/template.yaml"
    # Which tool installed it: an installer re-applies a Terraform install with
    # terraform apply from its root configuration, which holds its parameters.
    deployer = raw.get("deployer")
    if deployer is not None:
        if deployer not in _DEPLOYERS:
            raise ValueError(f"artifact.deployer must be one of {list(_DEPLOYERS)}")
        artifact["deployer"] = deployer
    if raw.get("parameters") is not None:
        artifact["parameters"] = _parameters(raw["parameters"])
    return {"artifact": artifact}


# Mirrors _LICENSE_MODES in check_feature_entitlement. An unrecognised value is
# dropped rather than persisted: the row is the highest-priority input to the
# host's authority resolution, so letting a typo through would silently pick an
# authority nobody chose. Dropping it falls back to the catalog entry.
_LICENSE_MODES = ("none", "simulated", "marketplace-live")


def _validate_input(payload: Dict[str, Any]) -> None:
    missing = [f for f in _REQUIRED_FIELDS if not payload.get(f)]
    if missing:
        raise ValueError(f"registerFeature input missing required fields: {missing}")
    feature_id = payload["featureId"]
    # featureId must be a DNS/S3-prefix-safe slug (lowercase letters, digits, hyphens).
    # Also used as a session-tag value so it must avoid whitespace.
    if not feature_id.replace("-", "").isalnum() or feature_id != feature_id.lower():
        raise ValueError(
            f"Invalid featureId {feature_id!r}: must be lowercase alphanumerics and hyphens only"
        )
    if len(feature_id) > 63:
        raise ValueError(f"Invalid featureId {feature_id!r}: max length 63")


def _own_account(context: Any) -> str:
    """This function's account, from the invocation's own ARN.

    Read from the context rather than from STS GetCallerIdentity: it is on every
    invocation, costs no network call, and names the account the function runs in,
    which is the account whose Workflow API the registration is for.
    """
    arn = getattr(context, "invoked_function_arn", "") or ""
    parts = arn.split(":")
    if len(parts) < 5 or not re.fullmatch(r"\d{12}", parts[4]):
        raise ValueError(
            "registerFeature cannot determine its own account, so it cannot check "
            "workflowServicePrincipals; the registration is rejected"
        )
    return parts[4]


def _validate_principals(raw: Any, account: str) -> Dict[str, List[str]]:
    """The map with each role list sorted, or a ValueError naming what is wrong."""
    if not isinstance(raw, dict) or not raw:
        raise ValueError(
            "workflowServicePrincipals must be a non-empty map of role ARN to service roles"
        )
    out: Dict[str, List[str]] = {}
    for arn, roles in raw.items():
        match = _ROLE_ARN.match(arn) if isinstance(arn, str) else None
        if not match:
            raise ValueError(
                f"workflowServicePrincipals key {arn!r} is not a plain IAM role ARN "
                "(arn:<partition>:iam::<account>:role/<name>, no wildcard, not an "
                "assumed-role session)"
            )
        if match.group(2) != account:
            raise ValueError(
                f"workflowServicePrincipals role {arn} is not in this account ({account})"
            )
        if (
            not isinstance(roles, list)
            or not roles
            or not all(isinstance(r, str) for r in roles)
            or len(set(roles)) != len(roles)
            or not set(roles) <= set(_SERVICE_ROLES)
        ):
            raise ValueError(
                f"workflowServicePrincipals[{arn}] must be a non-empty list of distinct "
                f"service roles from {', '.join(_SERVICE_ROLES)}"
            )
        out[arn] = sorted(roles)
    return out


def _stack_role_names(stack_id: str) -> set:
    """Physical ids (role names) of the AWS::IAM::Role resources of one stack."""
    names = set()
    kwargs: Dict[str, Any] = {"StackName": stack_id}
    try:
        while True:
            page = _cloudformation.list_stack_resources(**kwargs)
            for summary in page.get("StackResourceSummaries", []):
                if summary.get("ResourceType") == "AWS::IAM::Role":
                    names.add(summary.get("PhysicalResourceId", ""))
            token = page.get("NextToken")
            if not token:
                return names
            kwargs["NextToken"] = token
    except (ClientError, BotoCoreError) as exc:
        raise ValueError(
            f"cannot list the resources of the registering stack {stack_id} to check "
            f"workflowServicePrincipals ({type(exc).__name__}); the registration is "
            "rejected"
        ) from exc


def _check_stack_roles(stack_id: str, principals: Dict[str, List[str]]) -> None:
    """A CloudFormation install: every role is an AWS::IAM::Role of the stack."""
    stack_roles = _stack_role_names(stack_id)
    missing = sorted(
        arn for arn in principals if _ROLE_ARN.match(arn).group(4) not in stack_roles
    )
    if missing:
        raise ValueError(
            "workflowServicePrincipals names roles that are not AWS::IAM::Role "
            f"resources of the registering stack: {', '.join(missing)}"
        )


def _is_generated_role_name(role_name: str, deployment: str, region: str) -> bool:
    """Whether `role_name` is a name the deployment's Terraform module generates
    for a role of its own template.

    The translator (terraform/translator/idp_tf/aws_mappers.py, `default_name` and
    `IamRoleMapper._retained_name`) names a role `<head>-<hash>`, or
    `<head>-<hash>-<unix time>` for one the template retains on delete, where
    `<head>` is `<deployment>-<LogicalId>` cut to 55 (44) characters and `<hash>`
    the first 8 hex digits of md5(`<deployment>-<LogicalId>-<region>`). A logical id
    is alphanumeric, so the text after `<deployment>-` holds no hyphen: a role of
    a nested module (`<deployment>-<NestedId>-...`) or of another deployment whose
    name starts with this one's does not match. When `<head>` was not cut, the
    logical id is all there and the hash is checked; when it was, the hash covers
    characters the name no longer holds, so the shape is all that can be checked.
    """
    prefix = f"{deployment}-"
    for limit, form in _GENERATED_ROLE_NAME_FORMS:
        match = form.match(role_name)
        if not match:
            continue
        head, digest = match.group("head"), match.group("hash")
        logical_id = head[len(prefix) :]
        if not (
            head.startswith(prefix)
            and len(head) <= limit
            and _LOGICAL_ID.match(logical_id)
        ):
            continue
        expected = hashlib.md5(  # nosec B324 - a name, as the translator makes it
            f"{head}-{region}".encode(), usedforsecurity=False
        ).hexdigest()[:8]
        if len(head) < limit and digest != expected:
            continue
        return True
    return False


def _terraform_role_check(
    payload: Dict[str, Any], principals: Dict[str, List[str]], context: Any
) -> None:
    """A Terraform install: every role is one its own module generates.

    A Terraform install has no stack to list: the bridge sends a stack id naming
    only the deployment. What stands in for the stack's resource list is the name
    the extension's module gives each role it creates from its template
    (`_is_generated_role_name`), for the deployment an install of this extension
    on this host takes, `<MainStackName>-feature-<featureId>`. An IAM role cannot be
    renamed, so a role created under any other name never qualifies. Only a host
    deployed with Terraform accepts this: on a CloudFormation host the stack check
    is available for every install route the host supports, so a `/terraform`
    registration there is held to it.
    """
    stack_id = payload["stackId"]
    feature_id = payload["featureId"]
    if _HOST_DEPLOYMENT_TOOL != "terraform":
        raise ValueError(
            f"workflowServicePrincipals cannot be checked for {feature_id}: "
            f"it was installed with Terraform (stack id {stack_id}), and this host "
            "was deployed with CloudFormation, which accepts service principals only "
            "from an extension installed as a CloudFormation stack, whose roles it "
            "checks against the stack's resources; the registration is rejected. "
            "Install the extension with CloudFormation (idp-feature-cli deploy "
            "without --terraform, or the Extensions page)"
        )
    arn = (getattr(context, "invoked_function_arn", "") or "").split(":")
    match = _TERRAFORM_STACK_ID.match(stack_id)
    if not match:
        raise ValueError(
            f"stack id {stack_id!r} is not the one the Terraform custom-resource "
            "bridge sends (arn:<partition>:cloudformation:<region>:<account>:"
            "stack/<name>/terraform), so workflowServicePrincipals cannot be checked; "
            "the registration is rejected"
        )
    partition, region, stack_account, deployment = match.groups()
    if len(arn) < 5 or (arn[1], arn[3], arn[4]) != (partition, region, stack_account):
        raise ValueError(
            f"stack id {stack_id} is not in this function's partition, Region and "
            "account, so workflowServicePrincipals cannot be checked; the "
            "registration is rejected"
        )
    expected = f"{_MAIN_STACK_NAME}-feature-{feature_id}"
    if not _MAIN_STACK_NAME or deployment != expected:
        raise ValueError(
            f"the Terraform deployment {deployment!r} is not named "
            f"{expected!r}, the name an install of {feature_id} on this host takes, "
            "so its workflowServicePrincipals cannot be checked; the registration is "
            "rejected. Install the extension under that name (idp-feature-cli deploy "
            "--terraform without --stack-name)"
        )
    outside = sorted(
        role_arn
        for role_arn in principals
        if _ROLE_ARN.match(role_arn).group(1) != partition
        or not _is_generated_role_name(
            _ROLE_ARN.match(role_arn).group(4), deployment, region
        )
    )
    if outside:
        raise ValueError(
            "workflowServicePrincipals names roles that are not roles of the "
            f"registering Terraform deployment {deployment!r}: {', '.join(outside)}. "
            "On a Terraform host a nominated role must have the name the "
            "extension's Terraform module generates for a role of its own top-level "
            f"template, '{deployment}-<LogicalId>-<hash>'. Leave RoleName unset on "
            "that role in the extension's template and declare it in the top-level "
            "template, not a nested one"
        )


def _catalog_service_roles(feature_id: str) -> Optional[List[str]]:
    """The `workflowServiceRoles` the feature's catalog entry declares, or None.

    None means no catalog, no entry for the feature, or an entry without the list;
    an unreadable catalog counts as none, which stores the registration pending
    rather than approving anything.
    """
    if not _CONFIGURATION_BUCKET:
        return None
    try:
        body = _s3.get_object(Bucket=_CONFIGURATION_BUCKET, Key=_CATALOG_KEY)["Body"]
        catalog = json.loads(body.read().decode("utf-8"))
    except (ClientError, BotoCoreError, ValueError) as exc:
        logger.warning(
            "Could not read the catalog to check %s's service roles (%s); its "
            "registration is stored pending",
            feature_id,
            type(exc).__name__,
        )
        return None
    features = catalog.get("features") if isinstance(catalog, dict) else None
    for entry in features if isinstance(features, list) else []:
        if isinstance(entry, dict) and entry.get("featureId") == feature_id:
            roles = entry.get("workflowServiceRoles")
            if isinstance(roles, list) and roles:
                return [r for r in roles if isinstance(r, str)]
            return None
    return None


def _within(new: Dict[str, List[str]], old: Any) -> bool:
    """True when every principal and role of `new` is already in `old`."""
    if not isinstance(old, dict):
        return False
    return all(set(roles) <= set(old.get(arn) or []) for arn, roles in new.items())


def _service_role_fields(
    payload: Dict[str, Any], context: Any, existing: Dict[str, Any], now: str
) -> Dict[str, Any]:
    """The registration attributes for the row, or {} when the payload carries none."""
    raw = payload.get("workflowServicePrincipals")
    if raw is None:
        return {}
    account = _own_account(context)
    principals = _validate_principals(raw, account)
    if str(payload["stackId"]).endswith(_TERRAFORM_STACK_ID_SUFFIX):
        _terraform_role_check(payload, principals, context)
    else:
        _check_stack_roles(payload["stackId"], principals)
    requested = set().union(*principals.values())
    declared = _catalog_service_roles(payload["featureId"])
    fields: Dict[str, Any] = {"workflowServicePrincipals": principals}
    previous = existing.get("workflowServicePrincipals")
    keeps = _within(principals, previous) and existing.get("workflowServiceRolesStatus")
    if declared is not None:
        beyond = sorted(requested - set(declared))
        if beyond:
            raise ValueError(
                "workflowServicePrincipals requests service roles the catalog entry "
                f"for {payload['featureId']} does not declare: {', '.join(beyond)}"
            )
        if keeps == _APPROVED:
            approval = {
                "workflowServiceRolesApprovedBy": existing.get(
                    "workflowServiceRolesApprovedBy"
                ),
                "workflowServiceRolesApprovedAt": existing.get(
                    "workflowServiceRolesApprovedAt"
                ),
            }
        else:
            approval = {
                "workflowServiceRolesApprovedBy": {
                    "kind": "catalog",
                    "id": payload["featureId"],
                },
                "workflowServiceRolesApprovedAt": now,
            }
        return {**fields, "workflowServiceRolesStatus": _APPROVED, **approval}
    if keeps == _APPROVED:
        return {
            **fields,
            "workflowServiceRolesStatus": _APPROVED,
            "workflowServiceRolesApprovedBy": existing.get(
                "workflowServiceRolesApprovedBy"
            ),
            "workflowServiceRolesApprovedAt": existing.get(
                "workflowServiceRolesApprovedAt"
            ),
        }
    return {**fields, "workflowServiceRolesStatus": _PENDING}


def _register(payload: Dict[str, Any], context: Any = None) -> Dict[str, Any]:
    _validate_input(payload)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    table = _dynamodb.Table(_INSTALLED_FEATURES_TABLE)
    existing = (
        table.get_item(Key={"featureId": payload["featureId"]}).get("Item") or {}
        if payload.get("workflowServicePrincipals") is not None
        else {}
    )
    # Validated before anything is written: a rejected registration stores nothing.
    service_role_fields = _service_role_fields(payload, context, existing, now)
    host_value_fields = _host_value_fields(payload)
    artifact_fields = _artifact_fields(payload)

    item: Dict[str, Any] = {
        "featureId": payload["featureId"],
        "displayName": payload["displayName"],
        "installedVersion": payload["installedVersion"],
        "stackName": payload["stackName"],
        "stackId": payload["stackId"],
        "stackRegion": payload["stackRegion"],
        "uiBundlePath": payload["uiBundlePath"],
        "installedAt": now,
    }
    for f in _OPTIONAL_FIELDS:
        val = payload.get(f)
        if val:
            item[f] = val

    declared_mode = item.get("licenseMode")
    if declared_mode is not None and declared_mode not in _LICENSE_MODES:
        # Deliberately does NOT name a source file. The host has no idea where the
        # extension got this value: the bundled SDK bakes it from the manifest's
        # `marketplace.licenseMode`, but an extension is equally free to declare it
        # as a CloudFormation Mappings constant, a stack parameter, or anything
        # else its ui-deployer can read — the host only requires it in the payload.
        # An earlier version of this message told the operator to fix "the
        # manifest", which is wrong advice for any extension that declares it
        # elsewhere.
        logger.warning(
            "Feature %s sent licenseMode=%r in its registerFeature payload, which "
            "is not one of %s. Dropping it; the host will fall back to its catalog "
            "entry for this feature. Fix whatever the extension's ui-deployer "
            "reads the value from.",
            item["featureId"],
            declared_mode,
            ", ".join(_LICENSE_MODES),
        )
        item.pop("licenseMode")

    item.update(service_role_fields)
    item.update(host_value_fields)
    item.update(artifact_fields)
    table.put_item(Item=item)
    logger.info(
        "Registered feature %s v%s (stack %s)",
        item["featureId"],
        item["installedVersion"],
        item["stackName"],
    )

    # Return the InstalledFeature shape (no need for latestVersion in the mutation response).
    return {
        "featureId": item["featureId"],
        "displayName": item["displayName"],
        "installedVersion": item["installedVersion"],
        "latestVersion": None,
        "updateAvailable": False,
        "stackName": item["stackName"],
        "stackRegion": item["stackRegion"],
        "stackId": item["stackId"],
        "uiBundlePath": item["uiBundlePath"],
        "featureApiEndpoint": item.get("featureApiEndpoint"),
        "generationQueueArn": item.get("generationQueueArn"),
        "iconUrl": item.get("iconUrl"),
        "installedAt": item["installedAt"],
        "installedBy": item.get("installedBy"),
        "workflowServiceRolesStatus": item.get("workflowServiceRolesStatus"),
    }


def _unregister(feature_id: str, requested: Any = None) -> bool:
    """Delete the feature's row, unless the call is a stale removal.

    `requested` is the call's `featureVersion`. With none (an extension release
    older than the version guard) the row is deleted unconditionally, as it always
    was. With one, the row is read first: a removal naming an older release than
    the registered one is acknowledged and ignored (see feature_version_guard.py),
    and otherwise the delete is conditional on the row still holding the version
    that was read, so a registration landing between the read and the delete is
    not removed. A failed condition means that registration won, which is the same
    ignore case.
    """
    if not feature_id:
        raise ValueError("unregisterFeature requires a featureId")
    table = _dynamodb.Table(_INSTALLED_FEATURES_TABLE)
    if requested is None:
        # delete_item is a no-op if the item doesn't exist — return True either way
        # so a feature-stack's delete CR can idempotently retry.
        table.delete_item(Key={"featureId": feature_id})
        logger.info("Unregistered feature %s", feature_id)
        return True

    item = table.get_item(Key={"featureId": feature_id}, ConsistentRead=True).get(
        "Item"
    )
    installed = (item or {}).get("installedVersion")
    if is_stale_removal("unregisterFeature", feature_id, requested, installed, logger):
        return True
    if item is None:
        condition: Dict[str, Any] = {
            "ConditionExpression": "attribute_not_exists(featureId)"
        }
    elif installed is None:
        condition = {"ConditionExpression": "attribute_not_exists(installedVersion)"}
    else:
        condition = {
            "ConditionExpression": "installedVersion = :read",
            "ExpressionAttributeValues": {":read": installed},
        }
    try:
        table.delete_item(Key={"featureId": feature_id}, **condition)
    except ClientError as exc:
        if (
            exc.response.get("Error", {}).get("Code")
            != "ConditionalCheckFailedException"
        ):
            raise
        logger.warning(
            "unregisterFeature(%s): ignored, because a registration replaced version "
            "%s between reading the row and deleting it; that registration is kept",
            feature_id,
            installed,
        )
        return True
    logger.info("Unregistered feature %s (version %s)", feature_id, requested)
    return True


def handler(event: Dict[str, Any], context: Any) -> Any:
    """AppSync resolver entry point for both registerFeature and unregisterFeature."""
    logger.info(
        "register/unregister feature event: %s", sanitize_event_for_logging(event)
    )
    if not _INSTALLED_FEATURES_TABLE:
        raise RuntimeError("INSTALLED_FEATURES_TABLE env var is not configured")

    field = event.get("info", {}).get("fieldName", "")
    args = event.get("arguments", {}) or {}

    if field == "registerFeature":
        return _register(args.get("input", {}) or {}, context)
    if field == "unregisterFeature":
        return _unregister(args.get("featureId", ""), requested_version(args))

    raise ValueError(f"Unknown field for register_feature handler: {field!r}")
