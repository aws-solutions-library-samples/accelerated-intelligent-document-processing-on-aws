# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Custom resource Lambda: manage the AgentCore Runtime hosting the generator.

AgentCore Runtime has no native CloudFormation resource, so this control-plane
custom resource creates / updates / deletes it via the bedrock-agentcore-control
API (clone of the shape used by agentcore_gateway_manager). The container is
built at publish time and named by digest in ``ContainerUri``.

Create  -> CreateAgentRuntime (HTTP protocol, PUBLIC network), poll to READY.
Update  -> UpdateAgentRuntime with the template's container URI, so a new
           release's image (a new digest) reaches the runtime.
Delete  -> DeleteAgentRuntime.

The runtime ARN is returned as the ``AgentRuntimeArn`` output and the agent
runtime id is the PhysicalResourceId.

Under the custom-resource contract (``idp_common.cfn.custom_resource``): Create is
adopt-or-create, because the runtime's name is fixed per host stack and the resource
this one replaces may have made it. Delete removes the runtime on a stack delete; on
a rollback only a runtime this resource's own Create made, by its recorded id and
never by name, so the runtime the rolled-back resource still uses survives. A Delete
when a later update removed the resource removes the runtime its physical id names;
one when it renamed the resource removes nothing, because the successor adopted the
runtime (the contract's default cleanup).
"""

import logging
import time

import boto3
from botocore.exceptions import ClientError

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_READY = "READY"
_TERMINAL_FAIL = ("CREATE_FAILED", "UPDATE_FAILED")
_POLL_INTERVAL = 15
_MAX_WAIT = 780  # 13 minutes — stay within the Lambda 15-min ceiling


def _control_client():
    return boto3.client("bedrock-agentcore-control")


def _find_runtime_id(client, name):
    paginator = client.get_paginator("list_agent_runtimes")
    for page in paginator.paginate():
        for rt in page.get("agentRuntimes", []):
            if rt.get("agentRuntimeName") == name:
                return rt.get("agentRuntimeId")
    return None


def _wait_ready(client, runtime_id):
    elapsed = 0
    while elapsed < _MAX_WAIT:
        time.sleep(_POLL_INTERVAL)
        elapsed += _POLL_INTERVAL
        rt = client.get_agent_runtime(agentRuntimeId=runtime_id)
        status = rt.get("status")
        logger.info("Runtime %s status: %s (%ds)", runtime_id, status, elapsed)
        if status == _READY:
            return rt
        if status in _TERMINAL_FAIL:
            raise RuntimeError(f"AgentCore Runtime entered {status}")
    raise TimeoutError(f"Runtime {runtime_id} not READY within {_MAX_WAIT}s")


def _create_or_update(props):
    client = _control_client()
    name = props["AgentRuntimeName"]
    container_uri = props["ContainerUri"]
    role_arn = props["ExecutionRoleArn"]
    env = props.get("EnvironmentVariables", {}) or {}

    kwargs = dict(
        agentRuntimeArtifact={
            "containerConfiguration": {"containerUri": container_uri}
        },
        roleArn=role_arn,
        # PUBLIC gives the runtime outbound internet access. README.md ("What the
        # generator's model can do") records which of the model's tools can reach
        # the network and why VPC mode is not offered.
        networkConfiguration={"networkMode": "PUBLIC"},
        protocolConfiguration={"serverProtocol": "HTTP"},
        environmentVariables={k: str(v) for k, v in env.items()},
    )

    runtime_id = _find_runtime_id(client, name)
    adopted = bool(runtime_id)
    if runtime_id:
        logger.info("Updating existing runtime %s (%s)", name, runtime_id)
        client.update_agent_runtime(agentRuntimeId=runtime_id, **kwargs)
    else:
        logger.info("Creating runtime %s", name)
        resp = _create_with_slr_retry(client, name, kwargs)
        runtime_id = resp["agentRuntimeId"]

    try:
        rt = _wait_ready(client, runtime_id)
    except Exception as error:
        # Say what was made, so the rollback Delete can remove it (by id) rather
        # than leaving a runtime nothing owns.
        raise custom_resource.CreateFailed(
            f"{type(error).__name__}: {error}",
            physical_id=runtime_id,
            companion={} if adopted else {"made": True},
            adopted=adopted,
        ) from error
    return runtime_id, rt["agentRuntimeArn"], adopted


def _create_with_slr_retry(client, name, kwargs):
    """Create the runtime, tolerating service-linked-role propagation lag.

    The bedrock-agentcore SLR is created on first runtime creation and is
    eventually consistent; CreateAgentRuntime can transiently fail with a
    "Failed creating service linked role" message until it propagates.
    """
    last_err = None
    for attempt in range(6):
        try:
            return client.create_agent_runtime(agentRuntimeName=name, **kwargs)
        except ClientError as e:
            msg = str(e)
            if (
                "service linked role" in msg.lower()
                or "service-linked role" in msg.lower()
            ):
                last_err = e
                logger.info("SLR not ready (attempt %d), retrying in 10s", attempt + 1)
                time.sleep(10)
                continue
            raise
    raise last_err


_SENTINEL_IDS = {"pending", "synthesis-agentcore-runtime"}


def _delete(props, runtime_id):
    client = _control_client()
    name = props.get("AgentRuntimeName")
    target = runtime_id if runtime_id and runtime_id not in _SENTINEL_IDS else None
    if not target and name:
        target = _find_runtime_id(client, name)
    if not target:
        logger.info("No runtime to delete for %s", name)
        return
    _delete_runtime_id(client, target)


def _delete_runtime_id(client, target):
    try:
        client.delete_agent_runtime(agentRuntimeId=target)
        logger.info("Deleted runtime %s", target)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return
        raise


def create_runtime(request):
    runtime_id, runtime_arn, adopted = _create_or_update(request.properties)
    return custom_resource.Created(
        physical_id=runtime_id,
        data={"AgentRuntimeArn": runtime_arn, "AgentRuntimeId": runtime_id},
        adopted=adopted,
        companion={} if adopted else {"made": True},
    )


def update_runtime(request):
    runtime_id, runtime_arn, _adopted = _create_or_update(request.properties)
    data = {"AgentRuntimeArn": runtime_arn, "AgentRuntimeId": runtime_id}
    if runtime_id == request.physical_id:
        return custom_resource.Updated(data=data)
    # A runtime other than the one the id names (it was deleted outside the
    # stack and recreated): a replacement.
    return custom_resource.Updated(data=data, physical_id=runtime_id)


def delete_runtime(request):
    _delete(request.properties, request.physical_id)
    return "runtime deleted"


def delete_created_runtime(request):
    """Only a runtime this resource's own Create made, by its id."""
    if not request.companion.get("made"):
        return "this resource made no runtime; nothing deleted"
    _delete_runtime_id(_control_client(), request.physical_id)
    return f"deleted runtime {request.physical_id}"


def handler(event, context):
    logger.info("AgentCore Runtime custom resource: %s", event.get("RequestType"))
    return custom_resource.run(
        event,
        context,
        create=create_runtime,
        update=update_runtime,
        destroy=delete_runtime,
        remove_created=delete_created_runtime,
    )
