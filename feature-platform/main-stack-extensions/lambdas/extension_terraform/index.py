# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Extensions on a Terraform host: the generated configuration and the runner.

Serves three admin-only fields, on a host deployed with Terraform only
(``ExtensionTerraformFunction``, condition ``IsTerraformHost``):

``getExtensionTerraformConfiguration(featureId, action)``
    The Terraform root configuration and commands that install, update or
    uninstall the extension from the customer's own pipeline. Nothing is applied.
``startExtensionTerraformRun(featureId, action)``
    Starts the extension Terraform runner (an ECS Fargate task, condition
    ``IsExtensionTerraformRunner``) for the extension. Refused with ``Conflict``
    (409) while another run for it has not finished.
``getExtensionTerraformRun(featureId, runId, logToken)``
    One run's status and the next page of its log.

What a caller controls is the extension id and the action, nothing else. The
module is the one this host's catalog names, read only from where this release
publishes extensions (or a marketplace extension's seller bucket) and checked
against its sha256 (``IDPClient.terraform.host_extension_module``); the runner task
reads and checks it again itself, so the task does not depend on this function's
checks. The values the module is given are the host's (``MainStackName``,
``FeatureBucket`` and its permissions boundary).

Runs are rows of ``RUNS_TABLE`` (``featureId``, ``runId``). The row with
``runId = LOCK`` is the one-run-per-extension lock: it is written with a
condition, names the run holding it, and is released by the task when it ends.
A lock whose run's task has stopped (the task died without releasing it) is
taken over, so a crashed run does not block the extension for good.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

import boto3
from botocore.exceptions import BotoCoreError, ClientError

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
_INSTALLED_FEATURES_TABLE = os.environ.get("INSTALLED_FEATURES_TABLE", "")
_ARTIFACT_BUCKET = os.environ.get("ARTIFACT_BUCKET", "")
_ARTIFACT_PREFIX = os.environ.get("ARTIFACT_PREFIX", "")
# With the runner on, the boundary the runner's task puts on every role (the host's
# PermissionsBoundaryArn, else its ExtensionRoleBoundaryPolicy), so the generated
# configuration and its command apply what the runner applies.
_PERMISSIONS_BOUNDARY_ARN = os.environ.get("PERMISSIONS_BOUNDARY_ARN", "")
_RUNNER_ENABLED = os.environ.get("RUNNER_ENABLED", "false") == "true"
_RUNS_TABLE = os.environ.get("RUNS_TABLE", "")
_STATE_BUCKET = os.environ.get("STATE_BUCKET", "")
_STATE_KMS_KEY_ARN = os.environ.get("STATE_KMS_KEY_ARN", "")
# The host value LoggingBucketName: where a module's custom-resource bridge bucket
# logs its access.
_LOGGING_BUCKET_NAME = os.environ.get("LOGGING_BUCKET_NAME", "")
_RUNNER_CLUSTER = os.environ.get("RUNNER_CLUSTER", "")
_RUNNER_TASK_DEFINITION = os.environ.get("RUNNER_TASK_DEFINITION", "")
_RUNNER_LOG_GROUP = os.environ.get("RUNNER_LOG_GROUP", "")
_RUNNER_SUBNETS = os.environ.get("RUNNER_SUBNETS", "")
_RUNNER_SECURITY_GROUP = os.environ.get("RUNNER_SECURITY_GROUP", "")
_REGION = os.environ.get("AWS_REGION", "us-east-1")

#: The task's container (ExtensionTerraformRunnerTaskDefinition).
CONTAINER = "runner"
#: The lock row's sort key.
LOCK = "LOCK"
ACTIVE = ("PENDING", "RUNNING")
TERMINAL = ("SUCCEEDED", "FAILED")
#: A run's rows are kept this long (the table's TTL attribute).
RUN_RETENTION_SECONDS = 90 * 24 * 3600
#: How long a start may take between taking the lock and recording its task
#: (the run row, then RunTask). Within it a lock or a PENDING run with no task
#: is a start in progress, not a dead one.
STARTING_SECONDS = 300
#: Log events returned per poll.
LOG_PAGE = 500
#: The bundled extensions whose templates name a resource the runner's task role
#: may not create, and that name. A run of one would fail part way, so it is
#: refused before it starts; the Terraform configuration still installs it from a
#: pipeline. scripts/tests/test_extension_runner_names.py derives this set from
#: the templates and fails when it differs.
RUNNER_CANNOT_CREATE = {
    "decision-model-decider": (
        "its decider function is named by DeciderFunctionName (GENAIIDP-decider), "
        "which the host's decision-model routing reads"
    ),
    "idp-data-generator": (
        "its runtime manager's log group is /aws/lambda/<host>-idp-data-generator-"
        "runtime-manager, under Lambda's own prefix"
    ),
}
#: A run id as start_run makes it.
RUN_ID = re.compile(r"^r\d{13}-[0-9a-f]{8}$")

_s3 = boto3.client("s3")
_dynamodb = boto3.resource("dynamodb")
_ecs = boto3.client("ecs")
_logs = boto3.client("logs")
_ec2 = boto3.client("ec2")
_terraform = IDPClient(region=_REGION).terraform


class AuthorizationError(Exception):
    """A caller outside the admin group (the dispatcher answers 403)."""


class ResourceNotFound(Exception):
    """No such extension in the catalog, or no such run (404). Named for the
    dispatcher, which matches the class name across the invoke boundary."""


class Conflict(Exception):
    """Another run for the extension has not finished (409)."""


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


def _now() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[
            :-3
        ]
        + "Z"
    )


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


def _installed(feature_id: str) -> Optional[Dict[str, Any]]:
    if not _INSTALLED_FEATURES_TABLE:
        return None
    item = (
        _dynamodb.Table(_INSTALLED_FEATURES_TABLE)
        .get_item(Key={"featureId": feature_id})
        .get("Item")
    )
    return item or None


def _state_exists(state_key: str) -> bool:
    """Whether the runner holds a state of the extension: an object with a managed
    resource in it. An uninstall empties the state (``"resources": []``), and one
    whose object was left behind is no state, or a later update would plan a second
    install beside one made another way. An object that cannot be read as a state
    is a refusal, never "empty"."""
    try:
        response = _s3.get_object(Bucket=_STATE_BUCKET, Key=state_key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in (
            "404",
            "NoSuchKey",
            "NotFound",
        ):
            return False
        raise
    where = f"s3://{_STATE_BUCKET}/{state_key}"
    try:
        return _terraform.host_extension_state_holds_resources(
            response["Body"].read(), where
        )
    except IDPError as exc:
        raise ValueError(str(exc)) from None


def _runs():
    return _dynamodb.Table(_RUNS_TABLE)


def _shape(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "featureId": item.get("featureId"),
        "runId": item.get("runId"),
        "action": item.get("action"),
        "status": item.get("status"),
        "version": item.get("version"),
        "startedAt": item.get("startedAt"),
        "finishedAt": item.get("finishedAt"),
        "startedBy": item.get("startedBy"),
        "message": item.get("message"),
    }


def _age(stamp: Any) -> float:
    """Seconds since an ISO ``startedAt``; very large when it cannot be read."""
    try:
        started = datetime.datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return float("inf")
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return (now - started).total_seconds()


def _latest_run(feature_id: str) -> Optional[Dict[str, Any]]:
    response = _runs().query(
        KeyConditionExpression="featureId = :f AND begins_with(runId, :r)",
        ExpressionAttributeValues={":f": feature_id, ":r": "r"},
        ScanIndexForward=False,
        Limit=1,
    )
    items = response.get("Items") or []
    return items[0] if items else None


def _task_stopped(task_arn: Optional[str]) -> Tuple[bool, str]:
    """``(stopped, reason)``; a task ECS no longer knows of has stopped."""
    if not task_arn:
        return True, "the run's task was never started"
    response = _ecs.describe_tasks(cluster=_RUNNER_CLUSTER, tasks=[task_arn])
    tasks = response.get("tasks") or []
    if not tasks:
        return True, "the run's task is no longer known to ECS"
    task = tasks[0]
    if task.get("lastStatus") != "STOPPED":
        return False, ""
    container = next(
        (c for c in task.get("containers") or [] if c.get("name") == CONTAINER), {}
    )
    reason = task.get("stoppedReason") or "stopped"
    if container.get("exitCode") is not None:
        reason += f" (exit code {container['exitCode']})"
    return True, reason


def _reconcile(item: Dict[str, Any]) -> Dict[str, Any]:
    """A run the table says is active whose task has stopped without saying so
    (the task was killed, or never reached its own bookkeeping) is FAILED, and
    its lock released."""
    if item.get("status") not in ACTIVE:
        return item
    if not item.get("taskArn") and _age(item.get("startedAt")) < STARTING_SECONDS:
        return item  # its start has not recorded the task yet
    stopped, reason = _task_stopped(item.get("taskArn"))
    if (
        stopped
        and "no longer known" in reason
        and _age(item.get("startedAt")) < STARTING_SECONDS
    ):
        # DescribeTasks is eventually consistent: a task started seconds ago may
        # not be listed yet. Within the start window that is not a stopped task.
        return item
    if not stopped:
        return item
    try:
        updated = _runs().update_item(
            Key={"featureId": item["featureId"], "runId": item["runId"]},
            UpdateExpression="SET #s = :failed, finishedAt = :t, message = :m",
            ConditionExpression="#s IN (:p, :r)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":failed": "FAILED",
                ":t": _now(),
                ":m": f"The runner task stopped before it reported a result: {reason}.",
                ":p": "PENDING",
                ":r": "RUNNING",
            },
            ReturnValues="ALL_NEW",
        )["Attributes"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        updated = (
            _runs()
            .get_item(Key={"featureId": item["featureId"], "runId": item["runId"]})
            .get("Item", item)
        )
    _release_lock(item["featureId"], item["runId"])
    return updated


def _release_lock(feature_id: str, run_id: str) -> None:
    try:
        _runs().delete_item(
            Key={"featureId": feature_id, "runId": LOCK},
            ConditionExpression="holder = :r",
            ExpressionAttributeValues={":r": run_id},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def _acquire_lock(feature_id: str, run_id: str) -> None:
    """Take the extension's lock for ``run_id``, or raise Conflict. A lock whose
    run has ended (or whose task has stopped) is taken over."""
    table = _runs()
    for _ in range(3):
        lock = table.get_item(Key={"featureId": feature_id, "runId": LOCK}).get("Item")
        if lock:
            holder = table.get_item(
                Key={"featureId": feature_id, "runId": lock.get("holder", "")}
            ).get("Item")
            starting = not holder and (
                time.time() - float(lock.get("lockedAt") or 0) < STARTING_SECONDS
            )
            if starting:
                raise Conflict(
                    f"Another run of {feature_id} is starting; try again shortly."
                )
            if holder and _reconcile(holder).get("status") in ACTIVE:
                raise Conflict(
                    f"A {holder.get('action')} run of {feature_id} started by "
                    f"{holder.get('startedBy')} at {holder.get('startedAt')} has not "
                    f"finished (run {holder.get('runId')})."
                )
            condition = "holder = :old"
            values: Dict[str, Any] = {":old": lock.get("holder", "")}
        else:
            condition = "attribute_not_exists(featureId)"
            values = {}
        try:
            table.put_item(
                Item={
                    "featureId": feature_id,
                    "runId": LOCK,
                    "holder": run_id,
                    "expiresAt": int(time.time()) + RUN_RETENTION_SECONDS,
                    "lockedAt": int(time.time()),
                },
                ConditionExpression=condition,
                **({"ExpressionAttributeValues": values} if values else {}),
            )
            return
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
    raise Conflict(f"Another run of {feature_id} is starting; try again.")


def _network() -> Dict[str, Any]:
    if _RUNNER_SUBNETS:
        config: Dict[str, Any] = {
            "subnets": [s for s in _RUNNER_SUBNETS.split(",") if s],
            "assignPublicIp": "DISABLED",
        }
        if _RUNNER_SECURITY_GROUP:
            config["securityGroups"] = [_RUNNER_SECURITY_GROUP]
        return {"awsvpcConfiguration": config}
    # A host not in a VPC: its functions run in the AWS-owned network, which a
    # task cannot use, so the task runs in the default VPC with a public IP and
    # the VPC's default security group (outbound only, nothing inbound from
    # outside the group).
    vpcs = _ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])
    vpc_ids = [v["VpcId"] for v in vpcs.get("Vpcs") or []]
    if not vpc_ids:
        raise ValueError(
            "This host is not deployed in a VPC and the account has no default VPC "
            f"in {_REGION}, so the runner has no network to run in. Redeploy the host "
            "with DeployInVPC=true, or use the Terraform configuration instead."
        )
    subnets = _ec2.describe_subnets(
        Filters=[
            {"Name": "vpc-id", "Values": vpc_ids[:1]},
            {"Name": "default-for-az", "Values": ["true"]},
        ]
    )
    ids = sorted(s["SubnetId"] for s in subnets.get("Subnets") or [])
    if not ids:
        raise ValueError(f"The default VPC {vpc_ids[0]} has no default subnets.")
    ids = _subnets_with_internet_egress(vpc_ids[0], ids)
    return {"awsvpcConfiguration": {"subnets": ids, "assignPublicIp": "ENABLED"}}


#: VPC Block Public Access modes that drop a public-IP task's traffic through an
#: internet gateway: block-ingress drops the replies to its outbound requests (it
#: lets only NAT-gateway and egress-only-gateway traffic through), and
#: block-bidirectional drops both directions.
_BPA_BLOCKING_MODES = ("block-ingress", "block-bidirectional")
#: Per account mode, the exclusion modes under which a public-IP task's outbound
#: requests and their replies pass. An allow-egress exclusion applies only when
#: the account mode is block-bidirectional, so under block-ingress only an
#: allow-bidirectional one lets the task through.
_BPA_PASSING_EXCLUSION_MODES = {
    "block-bidirectional": ("allow-egress", "allow-bidirectional"),
    "block-ingress": ("allow-bidirectional",),
}
_BPA_ACTIVE_STATES = ("create-complete", "update-complete")


def _bpa_passing_resources(modes: Tuple[str, ...]) -> set:
    """The ids (``vpc-...``, ``subnet-...``) of every active Block Public Access
    exclusion whose mode is one of ``modes``."""
    found = set()
    token = None
    while True:
        page = _ec2.describe_vpc_block_public_access_exclusions(
            MaxResults=1000, **({"NextToken": token} if token else {})
        )
        for entry in page.get("VpcBlockPublicAccessExclusions") or []:
            if (
                entry.get("State") in _BPA_ACTIVE_STATES
                and entry.get("InternetGatewayExclusionMode") in modes
            ):
                found.add(str(entry.get("ResourceArn") or "").rsplit("/", 1)[-1])
        token = page.get("NextToken")
        if not token:
            return found


def _subnets_with_internet_egress(vpc_id: str, subnet_ids: List[str]) -> List[str]:
    """``subnet_ids`` of ``vpc_id`` narrowed to those from which a task with a
    public IP reaches the internet under the account's VPC Block Public Access.

    With the setting off, or an exclusion on the VPC that lets the task's traffic
    through, that is every subnet; with only some subnets excluded, those. When it
    blocks every one, the run is refused here, before a task is started: the task
    would only time out pulling its image from ECR and stop with a
    ResourceInitializationError that names neither cause nor remedy.

    Route tables are not read, so a default VPC whose subnets reach the internet
    through a NAT gateway (which block-ingress allows) is refused too; such a
    host is better deployed with DeployInVPC=true naming those subnets.

    If the setting cannot be read (a permissions boundary or SCP denying it, or a
    partition without the API), the subnets are used as they are and a warning is
    logged, rather than refusing a host whose
    network may be fine.
    """
    try:
        options = (
            _ec2.describe_vpc_block_public_access_options().get(
                "VpcBlockPublicAccessOptions"
            )
            or {}
        )
        mode = options.get("InternetGatewayBlockMode") or "off"
        if mode not in _BPA_BLOCKING_MODES:
            return subnet_ids
        exclusion_modes = _BPA_PASSING_EXCLUSION_MODES[mode]
        passing = _bpa_passing_resources(exclusion_modes)
    except (ClientError, BotoCoreError) as exc:
        logger.warning(
            "Could not read VPC Block Public Access settings (%s); starting the "
            "runner in %s without checking them",
            exc.response.get("Error", {}).get("Code")
            if isinstance(exc, ClientError)
            else type(exc).__name__,
            vpc_id,
        )
        return subnet_ids
    if vpc_id in passing:
        return subnet_ids
    reachable = [s for s in subnet_ids if s in passing]
    if reachable:
        return reachable
    remedies = []
    # An organization's declarative policy can forbid exclusions, and then that
    # remedy is not one the account can take.
    if options.get("ExclusionsAllowed") != "not-allowed":
        remedies.append(
            f"add a Block Public Access exclusion with {' or '.join(exclusion_modes)} "
            f"for {vpc_id} or one of its default subnets"
        )
    remedies.append(
        "redeploy the host with DeployInVPC=true in subnets with a NAT gateway"
    )
    remedies.append("apply the Terraform configuration from your own pipeline instead")
    raise ValueError(
        "The extension Terraform runner cannot start. This host is not deployed in "
        f"a VPC, so the runner's task runs in the default VPC {vpc_id} with a "
        f"public IP, and VPC Block Public Access in {_REGION} is {mode}, which "
        "blocks that task's traffic through the internet gateway, so it could not "
        "pull its image or reach AWS. To use the runner, "
        + ", or ".join(remedies)
        + "."
    )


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
        # The runner's state location, so the configuration, idp-feature-cli and
        # the runner share one state per extension.
        runner_state_bucket=_STATE_BUCKET if _RUNNER_ENABLED else None,
        runner_state_kms_key_id=_STATE_KMS_KEY_ARN or None,
        access_log_bucket=_LOGGING_BUCKET_NAME or None,
    )
    active = None
    if _RUNNER_ENABLED:
        latest = _latest_run(feature_id)
        if latest:
            latest = _reconcile(latest)
            if latest.get("status") in ACTIVE:
                active = _shape(latest)
    return {
        "featureId": feature_id,
        "action": action,
        "deploymentTool": _HOST_DEPLOYMENT_TOOL,
        "runnerEnabled": _RUNNER_ENABLED,
        "version": module.version,
        "stackName": generated["stackName"],
        "moduleUrl": module.module_url,
        "moduleSha256": module.sha256,
        "files": generated["files"],
        "commands": generated["commands"],
        "backendNote": generated["backendNote"],
        "cliCommand": generated["cliCommand"],
        "activeRun": active,
    }


def _check_action_against_install(
    feature_id: str, action: str, names: Dict[str, str]
) -> None:
    stack_name = names["stackName"]
    installed = _installed(feature_id)
    if action == "install":
        # With runner state, an install applies the module again: it finishes
        # an install that failed part way (Terraform resumes from the state),
        # registered or not, and changes nothing that is already in place.
        if installed and not _state_exists(names["stateKey"]):
            raise ValueError(
                f"{feature_id} is already installed ({installed.get('installedVersion')}) "
                f"and the runner holds no state for {stack_name}, so it was installed "
                "another way; update or uninstall it the way it was installed."
            )
        return
    if not _state_exists(names["stateKey"]):
        if (
            installed
            and (installed.get("artifact") or {}).get("deployer") != "terraform"
        ):
            raise ValueError(
                f"{feature_id} was installed with CloudFormation, so the runner, "
                f"which holds no state for {stack_name}, cannot {action} it; "
                f"{action} its stack {installed.get('stackName') or stack_name} "
                "with CloudFormation."
            )
        command = None
        try:
            command = _terraform.host_extension_refusal_command(
                _catalog_entry(feature_id),
                host=_MAIN_STACK_NAME,
                region=_REGION,
                action=action,
                artifact_bucket=_ARTIFACT_BUCKET,
                artifact_prefix=_ARTIFACT_PREFIX,
            )
        except (ResourceNotFound, ReportedServerError):
            command = None
        if action == "uninstall":
            # Nothing is left to manage after an uninstall, so the tail says what
            # goes with it rather than that the runner can manage it afterwards.
            does = (
                "uninstalls it, and its registration on this host goes with it, "
                "as with an uninstall here."
            )
            fallback = (
                " Use idp-feature-cli deploy --terraform --terraform-state runner "
                "--destroy from the directory it was installed from, which "
                "uninstalls it there."
            )
        else:
            does = (
                f"{action}s it and moves its state to the runner's, after which "
                "the runner can manage it too."
            )
            fallback = (
                " Use idp-feature-cli deploy --terraform --terraform-state runner "
                "from the directory it was installed from, which moves its state "
                "to the runner's."
            )
        how = (
            f" From the machine it was installed from, run `{command}` (pass the "
            "--terraform-dir it was installed with if that is not the default): "
            "it " + does
            if command
            else fallback
        )
        raise ValueError(
            f"{feature_id} has no state where this host's extension Terraform runner "
            f"keeps it (s3://{_STATE_BUCKET}/{names['stateKey']}), so the runner "
            f"cannot {action} it: it was installed outside the runner, with its "
            "state somewhere else." + how
        )


def start_run(args: Dict[str, Any], started_by: str) -> Dict[str, Any]:
    if not _RUNNER_ENABLED:
        raise ValueError(
            "The extension Terraform runner is off on this host "
            "(EnableExtensionTerraformRunner=false); use the Terraform configuration."
        )
    feature_id = args.get("featureId")
    names = _terraform.host_extension_names(_MAIN_STACK_NAME, feature_id)
    action = _terraform.check_host_extension_action(args.get("action"))
    if action != "uninstall" and feature_id in RUNNER_CANNOT_CREATE:
        raise ValueError(
            f"The extension Terraform runner cannot install {feature_id}: "
            f"{RUNNER_CANNOT_CREATE[feature_id]}, outside the "
            f"{_MAIN_STACK_NAME}-feature-* names it may create. Apply the "
            "Terraform configuration from your own pipeline instead."
        )
    # How the extension was installed decides first: a refusal for one installed
    # another way names the way to do it. Then, before starting anything, the
    # module must be usable; the task checks it again for itself.
    _check_action_against_install(feature_id, action, names)
    module = _module(feature_id) if action != "uninstall" else None
    # Before the lock and the run record, so a network the task cannot use is a
    # refusal the caller reads, not a run that fails.
    try:
        network = _network()
    except (ClientError, BotoCoreError) as exc:
        raise ReportedServerError(
            f"Could not find a network for the runner task: {exc}"
        ) from None
    run_id = f"r{int(time.time() * 1000):013d}-{secrets.token_hex(4)}"
    _acquire_lock(feature_id, run_id)
    item = {
        "featureId": feature_id,
        "runId": run_id,
        "action": action,
        "status": "PENDING",
        "version": module.version if module else None,
        "startedAt": _now(),
        "startedBy": started_by,
        "expiresAt": int(time.time()) + RUN_RETENTION_SECONDS,
    }
    _runs().put_item(Item={k: v for k, v in item.items() if v is not None})
    try:
        response = _ecs.run_task(
            cluster=_RUNNER_CLUSTER,
            taskDefinition=_RUNNER_TASK_DEFINITION,
            launchType="FARGATE",
            count=1,
            networkConfiguration=network,
            startedBy=run_id[:36],
            overrides={
                "containerOverrides": [
                    {
                        "name": CONTAINER,
                        "environment": [
                            {"name": "RUN_ID", "value": run_id},
                            {"name": "FEATURE_ID", "value": feature_id},
                            {"name": "ACTION", "value": action},
                        ],
                    }
                ]
            },
        )
        tasks = response.get("tasks") or []
        if not tasks:
            failures = response.get("failures") or []
            raise ReportedServerError(
                "ECS did not start the runner task: "
                + "; ".join(
                    f"{f.get('arn', '')} {f.get('reason', '')}" for f in failures
                )
            )
    except Exception as exc:
        _runs().update_item(
            Key={"featureId": feature_id, "runId": run_id},
            UpdateExpression="SET #s = :f, finishedAt = :t, message = :m",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":f": "FAILED", ":t": _now(), ":m": str(exc)},
        )
        _release_lock(feature_id, run_id)
        if isinstance(exc, (ValueError, ReportedServerError)):
            raise
        raise ReportedServerError(f"Could not start the runner task: {exc}") from None
    task_arn = tasks[0]["taskArn"]
    _runs().update_item(
        Key={"featureId": feature_id, "runId": run_id},
        UpdateExpression="SET taskArn = :a",
        ExpressionAttributeValues={":a": task_arn},
    )
    logger.info("Started %s of %s as run %s (%s)", action, feature_id, run_id, task_arn)
    return {**_shape(item), "logLines": [], "nextLogToken": None}


def _log_page(
    task_arn: Optional[str], token: Optional[str]
) -> Tuple[List[str], Optional[str]]:
    if not task_arn:
        return [], token
    stream = f"run/{CONTAINER}/{task_arn.rsplit('/', 1)[-1]}"
    request: Dict[str, Any] = {
        "logGroupName": _RUNNER_LOG_GROUP,
        "logStreamName": stream,
        "startFromHead": True,
        "limit": LOG_PAGE,
    }
    if token:
        request["nextToken"] = token
    try:
        response = _logs.get_log_events(**request)
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "ResourceNotFoundException":
            return [], token  # the task has not written yet
        if code == "InvalidParameterException" and token:
            raise ValueError("logToken is not a token of this run's log") from None
        raise
    lines = [str(e.get("message", "")) for e in response.get("events") or []]
    return lines, response.get("nextForwardToken") or token


def get_run(args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not _RUNNER_ENABLED:
        return None
    feature_id = args.get("featureId")
    _terraform.host_extension_names(_MAIN_STACK_NAME, feature_id)
    run_id = args.get("runId")
    if run_id is not None and (not isinstance(run_id, str) or not RUN_ID.match(run_id)):
        raise ValueError("runId is not a run id")
    token = args.get("logToken")
    if token is not None and (not isinstance(token, str) or len(token) > 1024):
        raise ValueError("logToken must be a log token this operation returned")
    if run_id:
        item = (
            _runs().get_item(Key={"featureId": feature_id, "runId": run_id}).get("Item")
        )
    else:
        item = _latest_run(feature_id)
    if not item:
        return None
    item = _reconcile(item)
    lines, next_token = _log_page(item.get("taskArn"), token)
    return {**_shape(item), "logLines": lines, "nextLogToken": next_token}


def handler(event: Dict[str, Any], context: Any) -> Any:
    logger.info("extension terraform event: %s", sanitize_event_for_logging(event))
    if not _MAIN_STACK_NAME:
        raise RuntimeError("MAIN_STACK_NAME env var is not configured")
    started_by = _assert_admin(event)
    field = (event.get("info") or {}).get("fieldName")
    args = event.get("arguments") or {}
    if _HOST_DEPLOYMENT_TOOL != "terraform":
        raise ValueError(
            "This host was deployed with CloudFormation; install extensions with "
            "getFeatureLaunchUrl."
        )
    if field == "getExtensionTerraformConfiguration":
        return get_configuration(args)
    if field == "startExtensionTerraformRun":
        return start_run(args, started_by)
    if field == "getExtensionTerraformRun":
        return get_run(args)
    raise ValueError(f"unknown field {field!r}")
