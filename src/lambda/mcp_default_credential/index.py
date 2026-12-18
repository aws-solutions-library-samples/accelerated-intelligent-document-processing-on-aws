# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CloudFormation custom resource that records the stack-created MCP client
(``MCPConnectorClient``) in the MCP credential registry as "Default
(stack-created)".

From then on that client is resolved like any other credential, so an Admin can
narrow, disable, rotate or revoke it on the MCP Configuration page. Its row keeps
the access it always had (Author, no scope, write tools on), and is created
disabled where tenant isolation forbids an unscoped caller
(``idp_common.mcp_credentials.register_stack_default``).

A resource and a function of its own, like the interceptor attachment, so a
rollback or a downgrade deletes it with this code. Under the custom-resource
contract (``idp_common.cfn.custom_resource``):

* Create is adopt-or-create: a row that already exists (registered by the resource
  this one replaces, and perhaps narrowed by an Admin since) is adopted as it is.
* ``destroy`` removes the row (only a row of that kind) for the client its physical
  id names, on a stack delete, a failed first create or a Terraform destroy.
  ``update_cleanup`` is the contract's default, destroy unless renamed: a downgrade to
  a release without this resource removes the row, and the earlier interceptor
  resolves the client as it did before; a rename leaves it to the successor.
* An Update that names another client reports a new physical id, so the update's
  cleanup removes the previous client's row rather than leaving it behind.
* ``remove_created`` is the same callback: a rollback Delete removes a row this
  resource's Create made, and leaves an adopted one, which the resource the rollback
  returns to still relies on. (The old code removed that row here, so an upgrade
  that renamed the resource lost it.)

A failed removal is logged and answered with success, so it never blocks a
delete or a rollback.
"""

import logging
import os

import boto3

from idp_common import mcp_credentials
from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))


def _setting(props, prop: str, env: str, otherwise: str) -> str:
    """The resource property, else the function's environment, else ``otherwise``.

    ``otherwise`` for the isolation mode is ``Strict``, so a value that reached
    neither place registers the client disabled rather than unscoped."""
    return str(props.get(prop) or os.environ.get(env) or otherwise)


def _table(props):
    return boto3.resource("dynamodb").Table(str(props.get("TableName") or ""))


def _client_id(props) -> str:
    return str(props.get("ClientId") or "")


def register(request):
    """Register the row unless it exists; ``(physical id, existed)``."""
    props = request.properties
    client_id = _client_id(props)
    table = _table(props)
    existed = mcp_credentials.get_row(table, client_id) is not None
    row = mcp_credentials.register_stack_default(
        table,
        client_id,
        secret_arn=str(props.get("SecretArn") or ""),
        environ={
            "TENANT_ISOLATION_MODE": _setting(
                props, "TenantIsolationMode", "TENANT_ISOLATION_MODE", "Strict"
            ),
            "TENANT_GRANT_SOURCE": _setting(
                props, "TenantGrantSource", "TENANT_GRANT_SOURCE", "Manual"
            ),
        },
    )
    logger.info(
        f"Stack-created credential {client_id}: enabled={bool(row.get('enabled'))}"
        f"{' (existing row kept)' if existed else ''}"
    )
    return f"{client_id}|mcp-default-credential", existed


def create(request):
    physical_id, existed = register(request)
    return custom_resource.Created(physical_id=physical_id, adopted=existed)


def update(request):
    physical_id, existed = register(request)
    if physical_id != request.physical_id:
        # Another client: a replacement, whose cleanup Delete removes the old row. A
        # row that was already there is recorded as adopted, so a rollback keeps it.
        return custom_resource.Updated(
            physical_id=custom_resource.physical_id_with(physical_id, adopted=existed)
        )
    return custom_resource.Updated()


def _client_id_of(request):
    """The client the physical id names, else (an id from before) the property."""
    suffix = "|mcp-default-credential"
    if request.physical_id.endswith(suffix):
        return request.physical_id[: -len(suffix)]
    return _client_id(request.properties)


def remove_row(request):
    client_id = _client_id_of(request)
    try:
        removed = mcp_credentials.remove_stack_default(
            _table(request.properties), client_id
        )
    except Exception as exc:  # noqa: BLE001 - never block a delete/rollback
        logger.error(f"Could not remove the row: {exc}", exc_info=True)
        return f"could not remove the row: {exc}"
    logger.info(f"Removed the stack-created credential row: {removed}")
    return f"removed the stack-created credential row: {removed}"


def handler(event, context):
    return custom_resource.run(
        event, context, create=create, update=update, destroy=remove_row
    )
