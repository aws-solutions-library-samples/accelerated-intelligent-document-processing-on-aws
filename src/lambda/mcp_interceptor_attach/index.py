# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudFormation custom resource that attaches the MCP caller interceptor to the
stack's AgentCore Gateway, and detaches it on Delete.

A resource of its own, with a function of its own, rather than a step inside the
gateway custom resource, because of what a rollback runs. CloudFormation rolls a
failed update back by running the PREVIOUS template's handlers, and the previous
gateway manager does not know about the interceptor, so it could not take it off
again; the interceptor function would then be deleted while the gateway still
named it, and every MCP request would fail. As its own resource, a rollback or a
downgrade to a release without it deletes this resource, which runs this code's
Delete, before the interceptor function is removed.

Create and Update attach the interceptor and fail the stack operation if they
cannot. Under the custom-resource contract (``idp_common.cfn.custom_resource``):

* Create adopts when the gateway already carries exactly this interceptor. Otherwise
  it records the gateway's previous interceptor list (their function ARNs) in the
  physical id's companion record before replacing it.
* ``destroy`` (stack delete, failed first create, Terraform destroy) detaches the
  interceptor from the gateway the physical id names, and ``update_cleanup`` is the
  contract's default, destroy unless renamed: a downgrade, or an Update that moved to
  another gateway, detaches, and a rename leaves the attachment to the successor.
* ``remove_created`` (a rollback Delete of a Create that changed the list) restores the
  recorded previous list instead of emptying it: the resource the rollback returns to
  is not re-run, so emptying would leave the restored release with no interceptor
  . An adopted Create's rollback changes nothing.

A Delete always reports success, so a detach that fails cannot block a stack
deletion or a rollback; the gateway is either about to be deleted or is running a
handler that does not need it.

A gateway that the gateway custom resource could not create (it reports an id of
``N/A`` in a region where AgentCore is unavailable) has nothing to attach to.
"""

import logging
import os

import boto3

from idp_common import mcp_gateway
from idp_common.cfn import custom_resource

PHYSICAL_SUFFIX = "|interceptor"

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def _control(props):
    return boto3.client(
        "bedrock-agentcore-control",
        region_name=props.get("Region") or os.environ.get("AWS_REGION"),
    )


def _absent(gateway_id):
    return not gateway_id or gateway_id.startswith("N/A")


def _interceptor_arns(configurations):
    return [
        ((c.get("interceptor") or {}).get("lambda") or {}).get("arn") or ""
        for c in configurations or []
    ]


def _attach(request):
    props = request.properties
    gateway_id = str(props.get("GatewayId") or "")
    physical_id = f"{gateway_id}{PHYSICAL_SUFFIX}"
    if _absent(gateway_id):
        logger.warning("No gateway exists in this region; nothing to attach to")
        return physical_id, None
    control = _control(props)
    gateway = mcp_gateway.wait_until_ready(
        control, gateway_id, accept=mcp_gateway.UPDATABLE
    )
    previous = list(gateway.get("interceptorConfigurations") or [])
    # ensure_interceptor sets the gateway's whole interceptor list to this one,
    # so an Update naming a replaced function needs no separate detach.
    changed = mcp_gateway.ensure_interceptor(
        control, gateway_id, str(props.get("InterceptorArn") or "")
    )
    logger.info(f"Interceptor on {gateway_id}: changed={changed}")
    return physical_id, (previous if changed else None)


def create(request):
    physical_id, previous = _attach(request)
    if previous is None:
        return custom_resource.Created(physical_id=physical_id, adopted=True)
    return custom_resource.Created(
        physical_id=physical_id,
        companion={"previous": _interceptor_arns(previous)},
    )


def update(request):
    physical_id, _previous = _attach(request)
    # An Update naming another gateway changes the physical id, and
    # CloudFormation then sends the old one a Delete, which detaches there.
    if physical_id != request.physical_id:
        return custom_resource.Updated(physical_id=physical_id)
    return custom_resource.Updated()


def _target(request):
    """The gateway this resource was attached to: the one its physical id names.

    The properties can name another gateway (a replacement), and acting there would
    change the live one."""
    sent = request.physical_id
    target = sent[: -len(PHYSICAL_SUFFIX)] if sent.endswith(PHYSICAL_SUFFIX) else ""
    return "" if _absent(target) else target


def detach(request):
    target = _target(request)
    if not target:
        return "no gateway to detach from"
    try:
        detached = mcp_gateway.detach_interceptor(
            _control(request.properties),
            target,
            str(request.properties.get("InterceptorArn") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - never block a delete/rollback
        logger.error(f"Could not detach the interceptor: {exc}", exc_info=True)
        return f"could not detach the interceptor: {exc}"
    logger.info(f"Detach from {target}: changed={detached}")
    return f"detach from {target}: changed={detached}"


def restore_previous(request):
    target = _target(request)
    previous = request.companion.get("previous")
    if not target or not isinstance(previous, list):
        return "no previous interceptor list recorded; nothing restored"
    try:
        control = _control(request.properties)
        gateway = mcp_gateway.wait_until_ready(
            control, target, accept=mcp_gateway.UPDATABLE
        )
        configurations = [
            mcp_gateway.desired_interceptors(arn)[0] for arn in previous if arn
        ]
        control.update_gateway(
            **mcp_gateway.full_update_request(
                gateway,
                mcp_gateway.gateway_update_fields(control),
                interceptorConfigurations=configurations or None,
            )
        )
        mcp_gateway.wait_until_ready(control, target)
    except Exception as exc:  # noqa: BLE001 - never block a rollback
        logger.error(f"Could not restore the interceptors: {exc}", exc_info=True)
        return f"could not restore the previous interceptors: {exc}"
    logger.info(f"Restored the previous interceptors on {target}: {previous}")
    return f"restored the previous interceptors on {target}"


def handler(event, context):
    return custom_resource.run(
        event,
        context,
        create=create,
        update=update,
        destroy=detach,
        remove_created=restore_previous,
    )
