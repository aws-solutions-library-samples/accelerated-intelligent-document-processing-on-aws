# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The contract every custom-resource handler in this solution follows.

A custom resource's Delete does not only arrive when its stack is deleted. It also
arrives when an update replaces or renames the resource (in
``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS``), and when an update that created it fails
and rolls back. The rollback Deletes arrive in
``UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS``, not in
``UPDATE_ROLLBACK_IN_PROGRESS``: that was measured on throwaway stacks, and a handler
keyed on the second status alone treats the real rollback Delete as an ordinary
cleanup Delete. A handler that destroys on every Delete therefore destroys state that
its successor, or the resource the rollback returns to, still owns.

So the handler does not decide what a Delete does. :func:`run` reads the owning
stack's status (``DescribeStacks`` on ``event["StackId"]``, the stack itself, nested
or not; never ``DescribeStackResources``, which stops at 100 resources), classifies
the Delete (:func:`classify_delete`), and calls the handler's ``destroy`` or
``remove_created`` callback only where this table says so (:func:`delete_action`):

=====================================================  ======================  ======================
Stack status when the Delete arrives                   adopted by its Create   created by its Create
=====================================================  ======================  ======================
``DELETE_IN_PROGRESS`` (the stack is deleted)          destroy                 destroy
``ROLLBACK_IN_PROGRESS`` (a failed first create)       keep: the state         destroy
                                                       predates the stack
any ``UPDATE_ROLLBACK*`` (in practice                  keep: the resource the  remove what it
``UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS``)      rollback returns to     created
                                                       owns the state
``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS`` (a later       the handler's           the handler's
update removed, renamed or replaced the resource)      ``update_cleanup``      ``update_cleanup``
                                                       (by default: destroy    (by default: destroy
                                                       unless renamed)         unless renamed)
the Terraform bridge (``StackId`` ending ``/terraform``)  destroy              destroy
a status read the role's own policy refuses (an       keep: as any            remove what it
update's rollback has reverted the role; see below)    ``UPDATE_ROLLBACK*``    created
anything else, a status that cannot be reached, or     keep                    keep
a refusal by a boundary or service control policy
=====================================================  ======================  ======================

With the default ``update_cleanup=DESTROY_UNLESS_RENAMED`` the cleanup row is decided
by :func:`classify_cleanup`, from ``ListStackResources``: a replacement (the logical id
listed with another physical id) or a removal destroys; a rename (a resource holding
the same base physical id, one whose logical id extends this one's or is another
generation of it (``ResourceG2`` to ``ResourceG3``), or one sharing a ``Custom::``
type), or a resource list that cannot be read, keeps. ``DESTROY`` and ``KEEP`` are the fixed alternatives.

A Create that fails is recorded in its physical id as ``{"failed": true}`` and treated
as adopted by either kind of rollback, which then removes nothing, because what it
made or adopted is unknown; a ``create`` callback that knows raises :class:`CreateFailed` with the id
and companion a success would have reported.

A nested stack that its parent's update removes reports ``DELETE_IN_PROGRESS``, so its
handlers read that Delete as a stack delete. That is right when the update removes the
nested stack's resources for good, and would be wrong for a nested stack renamed by
its parent, whose successor adopts the state. No release renames one: the ``…G2``
renames are of custom resources only, and
``scripts/tests/test_custom_resource_renames.py`` fails if a nested stack of the main
template is renamed, or a ``renames.yaml`` entry names one.

The last row matters as much as the first. A rollback reverts a role the update
changed in place before CloudFormation sends the rollback Delete, so a permission the
update added (``cloudformation:DescribeStacks`` among them) can be gone when the
Delete arrives; measured, that made a handler raise without responding and left its
stack waiting an hour. A status the API cannot be reached for is answered without
acting. A status read that the role's own policy refuses ("no identity-based policy
allows") is classified as an update rollback: every function this solution declares
behind a custom resource may read its own stack, so that refusal means a rollback
reverted the role, and treating it as unknown would skip exactly the rollback actions
that exist for that case. A refusal by a permissions boundary or a service control
policy, which can arrive on any Delete, is answered without acting. Measured on an
upgrade from 0.6.16 rolled back after the neutraliser: the renamed test-set
notification resource could not restore the bucket's previous trigger, which was left
naming a function the rollback deleted.

Under the Terraform bridge (``terraform/bridge/index.py``) a Delete is sent by
``terraform destroy``, or after an Update that reported a new physical id; both are
real deletions of what that id names, and the bridge's ``StackId`` names no
CloudFormation stack, so it is classified from the id alone, without a call a
service control policy may deny.

**Create is adopt-or-create.** A handler's ``create`` callback looks for the state it
manages and, when it is already there, adopts it and returns ``Created(adopted=True)``
instead of resetting it. The adoption, and any other small record the handler needs at
its own rollback Delete (``Created(companion={...})``), travels in the physical id,
because a Delete carries the physical id and the resource properties but not the data
the Create returned: :func:`physical_id_with` appends ``;idp=<base64url JSON>`` to the
handler's own id, and :func:`split_physical_id` takes it apart again. When the stack
is ``UPDATE_IN_PROGRESS`` the Create is part of an update (a resource added or renamed
by it), which :attr:`Request.upgrade` reports; with ``create_during_upgrade="update"``
:func:`run` hands such a Create to the ``update`` callback with no old properties.

**An Update keeps the physical id CloudFormation sent.** A new id reads as a
replacement and is followed by a Delete of the old one; a handler that means a
replacement says so with ``Updated(physical_id=...)``.

**Every request is answered.** An exception from a callback is answered with
``FAILED`` and its message, except during an ``UPDATE_ROLLBACK*`` status and for a
Delete outside the destroy rows, which are answered with ``SUCCESS`` and the error
in the reason, because a failed rollback leaves the stack in
``UPDATE_ROLLBACK_FAILED``. A response that the invocation's timeout would otherwise
prevent is sent ``TIMEOUT_MARGIN_SECONDS`` before the deadline. Only an ``https``
``ResponseURL`` is used, and it is never logged.

``tests/unit/cfn/test_custom_resource.py`` holds the table and every rule above, and
``scripts/tests/test_custom_resource_contract.py`` checks every handler in the tree
against the contract.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, Mapping, Optional, Set, Tuple

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

LOG = logging.getLogger(__name__)

SUCCESS = "SUCCESS"
FAILED = "FAILED"

#: The suffix of the ``StackId`` the Terraform bridge sends (``.../stack/<name>/terraform``).
TERRAFORM_STACK_ID_SUFFIX = "/terraform"
#: Separates a handler's own physical id from the companion record appended to it.
COMPANION_SEPARATOR = ";idp="
#: The longest companion record (encoded) that is kept in a physical id. A larger one is
#: replaced by ``{"overflow": true}`` plus the adoption flag, and the handler is told.
MAX_COMPANION_CHARACTERS = 512
#: CloudFormation shows at most this much of a reason.
MAX_REASON = 3000
#: How long before the invocation's deadline an unanswered request is answered.
TIMEOUT_MARGIN_SECONDS = 10
#: Each blocking step of the response PUT (connect, send, read the reply).
RESPONSE_TIMEOUT_SECONDS = 15
RESPONSE_ATTEMPTS = 4


class DeleteKind(str, Enum):
    """Why a Delete arrived, from the owning stack's status."""

    STACK_DELETE = "stack-delete"
    CREATE_ROLLBACK = "create-rollback"
    UPDATE_ROLLBACK = "update-rollback"
    UPDATE_CLEANUP = "update-cleanup"
    TERRAFORM = "terraform"
    UNKNOWN = "unknown"


class DeleteAction(str, Enum):
    """What a Delete does."""

    DESTROY = "destroy"
    REMOVE_CREATED = "remove-created"
    KEEP = "keep"
    #: An ``update_cleanup`` choice only: destroy unless the update renamed the
    #: resource (:func:`classify_cleanup`), in which case the successor owns the state.
    DESTROY_UNLESS_RENAMED = "destroy-unless-renamed"


#: The type every custom resource may declare instead of a ``Custom::`` name of its
#: own. Two resources of this type need have nothing in common, so sharing it is no
#: sign of a rename.
GENERIC_CUSTOM_RESOURCE_TYPE = "AWS::CloudFormation::CustomResource"


class Cleanup(str, Enum):
    """Why a Delete arrived in ``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS``."""

    #: The logical id is still in the stack: the update replaced the resource (a new
    #: physical id), so what the old id names is no longer used.
    REPLACED = "replaced"
    #: The logical id is gone and another resource of the same type is in the stack:
    #: most likely a rename, whose successor has adopted the state.
    RENAMED = "renamed"
    #: Neither: the update removed the resource.
    REMOVED = "removed"
    #: The stack's resources could not be read.
    UNKNOWN = "unknown"


#: The kinds whose Delete is a real deletion of what the physical id names.
DESTROY_KINDS = frozenset(
    {DeleteKind.STACK_DELETE, DeleteKind.CREATE_ROLLBACK, DeleteKind.TERRAFORM}
)


class CustomResourceError(Exception):
    """A request that cannot be carried out; the message is the reason shown."""


class CreateFailed(CustomResourceError):
    """A Create that failed after making something its rollback Delete must remove.

    Raise it from a ``create`` callback with the physical id and companion record a
    successful Create would have reported, so ``remove_created`` can find what was
    made. Any other exception from a Create is recorded as ``{"failed": true}`` in
    the physical id, and an update's rollback then removes nothing, because what the
    failed Create made, or adopted, is unknown.
    """

    def __init__(
        self,
        message: str,
        physical_id: Optional[str] = None,
        companion: Optional[Mapping[str, Any]] = None,
        adopted: bool = False,
    ):
        super().__init__(message)
        self.physical_id = physical_id
        self.companion = dict(companion or {})
        self.adopted = adopted


# --- AWS --------------------------------------------------------------------------

_CLIENTS: Dict[str, Any] = {}


def region_of(event: Mapping[str, Any]) -> str:
    """The stack's Region, from its ARN, else the function's own."""
    parts = str(event.get("StackId", "")).split(":")
    if len(parts) > 3 and parts[2] == "cloudformation" and parts[3]:
        return parts[3]
    return os.environ.get("AWS_REGION", "")


def client(service: str, region: str = "") -> Any:
    """One client per service and Region per container; tests replace this.

    CloudFormation answers quickly or not at all, so a short connect timeout turns a
    VPC with no route to it into a prompt, logged fallback rather than a hang.
    """
    key = f"{service}:{region}"
    if key not in _CLIENTS:
        _CLIENTS[key] = boto3.client(
            service,
            region_name=region or None,
            config=Config(
                connect_timeout=5,
                read_timeout=20,
                retries={"mode": "standard", "max_attempts": 3},
            ),
        )
    return _CLIENTS[key]


# --- the stack ----------------------------------------------------------------------

#: ``(StackId, RequestId) -> status``, for the request being handled only.
_STATUS_CACHE: Dict[Tuple[str, str], Optional[str]] = {}
#: The ``(StackId, RequestId)`` whose status read was refused by IAM, if any.
_STATUS_DENIED: Set[Tuple[str, str]] = set()
#: The error codes of a refused ``DescribeStacks``.
DENIED_CODES = frozenset({"AccessDenied", "AccessDeniedException"})
#: What IAM says when the refusal is the role's own policy granting nothing, which is
#: what a reverted role produces. A permissions boundary or a service control policy
#: is named in its own message ("no permissions boundary allows", "explicit deny in a
#: service control policy"), and such a refusal is not read as a rollback.
REVERTED_ROLE_MESSAGE = "no identity-based policy allows"


def status_denied(event: Mapping[str, Any]) -> bool:
    """Whether reading this request's stack status was refused by the role's own policy.

    Every function this solution declares behind a custom resource may call
    ``DescribeStacks`` on its own stack (``scripts/tests/test_custom_resource_contract.py``
    fails a role that lacks it), so a refusal because no identity-based policy allows
    it means the role in force is not the one this release declared. That happens when
    an update's rollback has put a role it changed in place back to the previous
    release's policy, which it does before it sends the rollback Deletes. A refusal by
    a permissions boundary or a service control policy names that in its message and
    is not counted here: it can arrive on any Delete, so it keeps, as an unreachable
    status does.
    """
    return (
        str(event.get("StackId", "")),
        str(event.get("RequestId", "")),
    ) in _STATUS_DENIED


def is_terraform(event: Mapping[str, Any]) -> bool:
    """Whether the request comes from the Terraform bridge rather than CloudFormation."""
    return str(event.get("StackId", "")).endswith(TERRAFORM_STACK_ID_SUFFIX)


def stack_status(event: Mapping[str, Any]) -> Optional[str]:
    """The owning stack's status, or ``None`` when there is none to read.

    ``None`` means the request came from the Terraform bridge, no CloudFormation
    stack has this id, or the status could not be read (denied, unreachable); the
    last two are logged. Read once per request.
    """
    if is_terraform(event):
        return None
    stack_id = str(event.get("StackId", ""))
    key = (stack_id, str(event.get("RequestId", "")))
    if key in _STATUS_CACHE:
        return _STATUS_CACHE[key]
    status: Optional[str] = None
    _STATUS_DENIED.clear()
    if stack_id:
        try:
            stacks = (
                client("cloudformation", region_of(event))
                .describe_stacks(StackName=stack_id)
                .get("Stacks")
                or []
            )
            if stacks:
                status = str(stacks[0].get("StackStatus") or "") or None
        except ClientError as error:
            message = str(error.response.get("Error", {}).get("Message", error))
            LOG.warning("cannot read the status of %s: %s", stack_id, message)
            if (
                error.response.get("Error", {}).get("Code") in DENIED_CODES
                and REVERTED_ROLE_MESSAGE in message
            ):
                _STATUS_DENIED.add(key)
        except BotoCoreError as error:
            LOG.warning("cannot reach the CloudFormation API: %s", error)
        except Exception as error:  # noqa: BLE001 - an unreadable status must not raise
            LOG.warning("cannot read the status of %s: %r", stack_id, error)
    _STATUS_CACHE.clear()
    _STATUS_CACHE[key] = status
    return status


def in_rollback(status: Optional[str]) -> bool:
    """Any ``UPDATE_ROLLBACK*`` status, which is where an update's rollback runs."""
    return bool(status and status.startswith("UPDATE_ROLLBACK"))


def classify_delete(
    event: Mapping[str, Any], status: Optional[str] = None, *, read: bool = True
) -> DeleteKind:
    """Why this Delete arrived.

    ``status`` is the stack status when the caller has it; with ``read`` (the
    default) and no status, it is read with :func:`stack_status`.
    """
    if is_terraform(event):
        return DeleteKind.TERRAFORM
    if status is None and read:
        status = stack_status(event)
        if status is None and status_denied(event):
            # The rollback has reverted this function's role (see status_denied): the
            # Delete is that rollback's. Measured on an upgrade from a zip release,
            # where it is the only way a renamed resource's own rollback action runs.
            LOG.info(
                "the stack status read was refused: the role was reverted by a "
                "rollback, so this Delete is an update rollback's"
            )
            return DeleteKind.UPDATE_ROLLBACK
    if status == "DELETE_IN_PROGRESS":
        return DeleteKind.STACK_DELETE
    if status == "ROLLBACK_IN_PROGRESS":
        return DeleteKind.CREATE_ROLLBACK
    if in_rollback(status):
        return DeleteKind.UPDATE_ROLLBACK
    if status == "UPDATE_COMPLETE_CLEANUP_IN_PROGRESS":
        return DeleteKind.UPDATE_CLEANUP
    return DeleteKind.UNKNOWN


def delete_action(
    kind: DeleteKind,
    adopted: bool,
    update_cleanup: Optional["DeleteAction"] = None,
    cleanup: Optional["Cleanup"] = None,
) -> DeleteAction:
    """The table in this module's docstring, as a function.

    ``update_cleanup`` defaults to ``DESTROY_UNLESS_RENAMED``. ``cleanup`` is needed
    only for that choice in ``UPDATE_CLEANUP``; a rename, or a cleanup that could not
    be classified, keeps. State a first create adopted (it existed before the stack)
    is kept when that create rolls back.
    """
    if update_cleanup is None:
        update_cleanup = DeleteAction.DESTROY_UNLESS_RENAMED
    if kind is DeleteKind.CREATE_ROLLBACK and adopted:
        return DeleteAction.KEEP
    if kind in DESTROY_KINDS:
        return DeleteAction.DESTROY
    if kind is DeleteKind.UPDATE_ROLLBACK:
        return DeleteAction.KEEP if adopted else DeleteAction.REMOVE_CREATED
    if kind is DeleteKind.UPDATE_CLEANUP:
        if update_cleanup is DeleteAction.REMOVE_CREATED:
            raise ValueError(
                "update_cleanup is DESTROY, KEEP or DESTROY_UNLESS_RENAMED"
            )
        if update_cleanup is DeleteAction.DESTROY_UNLESS_RENAMED:
            if cleanup in (Cleanup.REPLACED, Cleanup.REMOVED):
                return DeleteAction.DESTROY
            return DeleteAction.KEEP
        return update_cleanup
    return DeleteAction.KEEP


def stack_resources(event: Mapping[str, Any]) -> Optional[list]:
    """The owning stack's resource summaries (``ListStackResources``, paginated), or
    ``None`` when they cannot be read. Never ``DescribeStackResources``, which stops
    at 100 resources."""
    stack_id = str(event.get("StackId", ""))
    if not stack_id or is_terraform(event):
        return None
    found: list = []
    params: Dict[str, Any] = {"StackName": stack_id}
    try:
        cfn = client("cloudformation", region_of(event))
        while True:
            page = cfn.list_stack_resources(**params)
            found.extend(page.get("StackResourceSummaries") or [])
            if not page.get("NextToken"):
                return found
            params["NextToken"] = page["NextToken"]
    except Exception as error:  # noqa: BLE001 - unreadable means keep
        LOG.warning("cannot list the resources of %s: %r", stack_id, error)
        return None


#: A generation suffix of the rename convention: ``G2``, ``G3``, ...
_GENERATION = re.compile(r"G(?:[2-9]|[1-9][0-9]+)$")


def generation_base(logical_id: str) -> str:
    """``logical_id`` without its generation suffix (``MergedDashboardG3`` to
    ``MergedDashboard``); every generation of one resource has the same base."""
    return _GENERATION.sub("", logical_id)


def classify_cleanup(event: Mapping[str, Any]) -> Cleanup:
    """Whether a cleanup Delete follows a replacement, a rename or a removal.

    Read from the stack's resource list. The resource's own logical id listed with a
    different physical id is a replacement, whatever its status. Another resource,
    not being deleted, is a successor and makes the Delete a rename when it holds the
    same base physical id (it adopted the state), when its logical id extends this
    one's, or has the same :func:`generation_base`, with the same type (the rename
    convention, ``Resource`` to ``ResourceG2`` to ``ResourceG3``),
    or when it shares a ``Custom::`` type; the generic type alone is no sign. Neither
    is a removal. A handler whose state survives a rename should make its physical id
    name the state, not the logical id, so the first rule applies whatever the new
    name. A stack holding two resources of one type that loses one
    reads as a rename, which keeps: the safe direction.
    """
    resources = stack_resources(event)
    if resources is None:
        return Cleanup.UNKNOWN
    logical_id = str(event.get("LogicalResourceId", ""))
    resource_type = str(event.get("ResourceType", ""))
    own_id = str(event.get("PhysicalResourceId", ""))
    own_base = split_physical_id(own_id)[0]
    renamed = False
    for resource in resources:
        listed_id = str(resource.get("PhysicalResourceId", ""))
        if resource.get("LogicalResourceId") == logical_id:
            if listed_id and listed_id != own_id:
                return Cleanup.REPLACED
            continue
        if str(resource.get("ResourceStatus", "")).startswith("DELETE"):
            continue
        listed_lid = str(resource.get("LogicalResourceId", ""))
        same_type = (
            bool(resource_type)
            and resource_type != GENERIC_CUSTOM_RESOURCE_TYPE
            and resource.get("ResourceType") == resource_type
        ) or (
            # The rename convention, with the same type: the successor's logical id
            # extends this one's (``Resource`` to ``ResourceG2``), or is another
            # generation of it (``ResourceG2`` to ``ResourceG3``).
            (
                listed_lid.startswith(logical_id)
                or generation_base(listed_lid) == generation_base(logical_id)
            )
            and resource.get("ResourceType") == resource_type
        )
        same_state = bool(own_base) and split_physical_id(listed_id)[0] == own_base
        if same_type or same_state:
            renamed = True
    return Cleanup.RENAMED if renamed else Cleanup.REMOVED


# --- physical ids -------------------------------------------------------------------


def default_physical_id(event: Mapping[str, Any]) -> str:
    """The id CloudFormation sent, else ``<stack name>-<logical id>``, which is the
    same on every run of the same resource in the same stack."""
    if event.get("PhysicalResourceId"):
        return str(event["PhysicalResourceId"])
    parts = str(event.get("StackId", "")).split("/")
    stack = parts[1] if len(parts) > 2 and parts[1] else ""
    logical = str(event.get("LogicalResourceId", "") or "resource")
    return f"{stack}-{logical}" if stack else logical


def physical_id_with(
    base: str, adopted: bool = False, companion: Optional[Mapping[str, Any]] = None
) -> str:
    """``base`` with the companion record appended, or ``base`` when there is none."""
    record: Dict[str, Any] = dict(companion or {})
    if adopted:
        record["adopted"] = True
    if not record:
        return base
    encoded = _encode(record)
    if len(encoded) > MAX_COMPANION_CHARACTERS:
        LOG.warning(
            "the companion record of %s is %d characters, over %d; only the adoption "
            "flag is kept",
            base,
            len(encoded),
            MAX_COMPANION_CHARACTERS,
        )
        encoded = _encode(
            {"adopted": True, "overflow": True} if adopted else {"overflow": True}
        )
    return f"{base}{COMPANION_SEPARATOR}{encoded}"


def split_physical_id(physical_id: Optional[str]) -> Tuple[str, Dict[str, Any]]:
    """``(the handler's own id, the companion record)``; a bad record reads as empty."""
    text = str(physical_id or "")
    base, separator, encoded = text.rpartition(COMPANION_SEPARATOR)
    if not separator:
        return text, {}
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        record = json.loads(base64.urlsafe_b64decode(padded.encode()).decode())
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return text, {}
    return (base, record) if isinstance(record, dict) else (text, {})


def _encode(record: Mapping[str, Any]) -> str:
    raw = json.dumps(record, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


# --- requests and results -------------------------------------------------------------


def is_custom_resource_event(event: Any) -> bool:
    """Whether ``event`` is a CloudFormation (or Terraform-bridge) custom-resource request."""
    return (
        isinstance(event, dict)
        and event.get("RequestType") in ("Create", "Update", "Delete")
        and "ResponseURL" in event
        and "StackId" in event
    )


class Request:
    """One custom-resource request, as the callbacks see it."""

    def __init__(self, event: Mapping[str, Any], context: Any = None):
        self.event = event
        self.context = context
        self.request_type = str(event.get("RequestType", ""))
        self.logical_id = str(event.get("LogicalResourceId", ""))
        self.stack_id = str(event.get("StackId", ""))
        self.properties: Dict[str, Any] = dict(event.get("ResourceProperties") or {})
        self.old_properties: Dict[str, Any] = dict(
            event.get("OldResourceProperties") or {}
        )
        self.physical_id, self.companion = split_physical_id(
            event.get("PhysicalResourceId")
        )
        #: Set by :func:`run` for a Delete.
        self.delete_kind: Optional[DeleteKind] = None

    @property
    def status(self) -> Optional[str]:
        """The owning stack's status (:func:`stack_status`)."""
        return stack_status(self.event)

    @property
    def adopted(self) -> bool:
        """Whether this resource's Create adopted state that already existed."""
        return bool(self.companion.get("adopted"))

    @property
    def failed_create(self) -> bool:
        """Whether this resource's Create failed without saying what it made."""
        return bool(self.companion.get("failed"))

    @property
    def upgrade(self) -> bool:
        """A Create that is part of an update of an existing stack."""
        return self.request_type == "Create" and self.status == "UPDATE_IN_PROGRESS"

    @property
    def stack_name(self) -> str:
        parts = self.stack_id.split("/")
        return parts[1] if len(parts) > 2 else ""


@dataclass
class Created:
    """What a Create returns: the handler's own physical id (``None`` for the default
    one), the response data, whether it adopted existing state, and any small record
    its rollback Delete needs."""

    physical_id: Optional[str] = None
    data: Dict[str, Any] = field(default_factory=dict)
    adopted: bool = False
    companion: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""


@dataclass
class Updated:
    """What an Update returns. ``physical_id`` only when the Update means a
    replacement, which CloudFormation follows with a Delete of the old id."""

    data: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    physical_id: Optional[str] = None


#: ``remove_created``'s default: the same callback as ``destroy``.
SAME_AS_DESTROY: Any = object()

Callback = Callable[[Request], Any]


@dataclass
class Response:
    """What is sent to CloudFormation."""

    status: str
    physical_id: str
    reason: str = ""
    data: Dict[str, Any] = field(default_factory=dict)
    no_echo: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "Status": self.status,
            "PhysicalResourceId": self.physical_id,
            "Reason": self.reason,
            "Data": self.data,
        }


def run(
    event: Mapping[str, Any],
    context: Any,
    *,
    create: Callable[[Request], Optional[Created]],
    update: Optional[Callable[[Request], Optional[Updated]]] = None,
    destroy: Optional[Callback] = None,
    remove_created: Any = SAME_AS_DESTROY,
    update_cleanup: DeleteAction = DeleteAction.DESTROY_UNLESS_RENAMED,
    create_during_upgrade: str = "create",
    no_echo: bool = False,
) -> Dict[str, Any]:
    """Handle one custom-resource request under the contract, and answer it.

    ``create`` and ``update`` (``create`` when omitted) do the work of those
    requests. ``destroy`` removes what the physical id names, and runs only in the
    destroy rows of the table; ``remove_created`` removes what this resource's own
    Create made, and runs only for a rollback Delete of a resource that did not adopt
    (``None`` when there is nothing to remove). ``update_cleanup`` is what a Delete in
    ``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS`` does. The return value is the response.
    """
    if create_during_upgrade not in ("create", "update"):
        raise ValueError("create_during_upgrade is 'create' or 'update'")
    request = Request(event, context)
    holder = _Answer(event, context, request)
    holder.arm()
    try:
        response = _handle(
            request,
            create=create,
            update=update or create,
            destroy=destroy,
            remove_created=destroy
            if remove_created is SAME_AS_DESTROY
            else remove_created,
            update_cleanup=update_cleanup,
            create_during_upgrade=create_during_upgrade,
            no_echo=no_echo,
        )
    except Exception as error:  # noqa: BLE001 - every request must be answered
        LOG.exception("%s %s failed", request.request_type, request.logical_id)
        response = _failure(request, error)
    holder.answer(response)
    return response.as_dict()


def _handle(
    request: Request,
    *,
    create: Callable[[Request], Any],
    update: Callable[[Request], Any],
    destroy: Optional[Callback],
    remove_created: Optional[Callback],
    update_cleanup: DeleteAction,
    create_during_upgrade: str,
    no_echo: bool,
) -> Response:
    if request.request_type == "Delete":
        if destroy is None and remove_created is None:
            # Nothing to decide, so no status read.
            reason = "Delete: this resource removes nothing on any Delete"
            LOG.info("%s %s", request.logical_id, reason)
            return Response(SUCCESS, _event_physical_id(request), reason)
        kind = classify_delete(request.event)
        request.delete_kind = kind
        cleanup = None
        if (
            kind is DeleteKind.UPDATE_CLEANUP
            and update_cleanup is DeleteAction.DESTROY_UNLESS_RENAMED
            and destroy is not None
        ):
            cleanup = classify_cleanup(request.event)
            LOG.info("cleanup Delete of %s: %s", request.logical_id, cleanup.value)
        # A Create that failed without saying what it made: an update's rollback
        # removes nothing, since what it made or adopted is unknown.
        adopted = request.adopted or (
            request.failed_create
            and kind in (DeleteKind.UPDATE_ROLLBACK, DeleteKind.CREATE_ROLLBACK)
        )
        action = delete_action(kind, adopted, update_cleanup, cleanup)
        callback = {
            DeleteAction.DESTROY: destroy,
            DeleteAction.REMOVE_CREATED: remove_created,
        }.get(action)
        if callback is None:
            reason = f"Delete in {kind.value}: {action.value}; nothing done"
        else:
            reason = (
                f"Delete in {kind.value}: {action.value}: {callback(request) or 'done'}"
            )
        LOG.info("%s %s", request.logical_id, reason)
        return Response(SUCCESS, _event_physical_id(request), reason)
    if request.request_type == "Create":
        if create_during_upgrade == "update" and request.upgrade:
            LOG.info("Create during an update of the stack: handled as an Update")
            request.old_properties = {}
            outcome = update(request) or Updated()
            created = Created(
                physical_id=outcome.physical_id,
                data=outcome.data,
                reason=outcome.reason,
            )
        else:
            created = create(request) or Created()
            if isinstance(created, Updated):
                created = Created(
                    created.physical_id, created.data, reason=created.reason
                )
        base = created.physical_id or default_physical_id(request.event)
        physical = physical_id_with(base, created.adopted, created.companion)
        data = dict(created.data)
        if created.adopted:
            data.setdefault("Adopted", "true")
        reason = created.reason or (
            "adopted existing state" if created.adopted else "created"
        )
        return Response(SUCCESS, physical, reason, data, no_echo)
    if request.request_type == "Update":
        outcome = update(request) or Updated()
        if isinstance(outcome, Created):
            outcome = Updated(outcome.data, outcome.reason)
        physical = outcome.physical_id or _event_physical_id(request)
        return Response(
            SUCCESS, physical, outcome.reason or "updated", outcome.data, no_echo
        )
    raise CustomResourceError(f"unknown RequestType {request.request_type!r}")


def _event_physical_id(request: Request) -> str:
    """The id CloudFormation sent, companion record included, unchanged."""
    return default_physical_id(request.event)


def _failure(request: Request, error: BaseException) -> Response:
    """The answer to a callback that raised."""
    message = (
        str(error)
        if isinstance(error, CustomResourceError)
        else f"{type(error).__name__}: {error}"
    )
    physical = default_physical_id(request.event)
    if request.request_type == "Create":
        if isinstance(error, CreateFailed):
            physical = physical_id_with(
                error.physical_id or physical, error.adopted, error.companion
            )
        else:
            physical = physical_id_with(physical, companion={"failed": True})
    if request.request_type == "Delete":
        kind = request.delete_kind or DeleteKind.UNKNOWN
        if kind not in DESTROY_KINDS:
            return Response(
                SUCCESS,
                physical,
                f"Delete in {kind.value} failed and was skipped: {message}",
            )
        return Response(FAILED, physical, message)
    status = None if is_terraform(request.event) else request.status
    if in_rollback(status):
        return Response(
            SUCCESS,
            physical,
            f"{status}: {message}; skipped so that the rollback completes",
        )
    return Response(FAILED, physical, message)


class _Answer:
    """Sends exactly one response, either when the handler finishes or just before the
    invocation's deadline, whichever comes first."""

    def __init__(self, event: Mapping[str, Any], context: Any, request: Request):
        self.event = event
        self.context = context
        self.request = request
        self.lock = threading.Lock()
        self.sent = False
        self.timer: Optional[threading.Timer] = None

    def arm(self) -> None:
        remaining = getattr(self.context, "get_remaining_time_in_millis", None)
        if not callable(remaining):
            return
        try:
            seconds = float(remaining()) / 1000.0 - TIMEOUT_MARGIN_SECONDS
        except (TypeError, ValueError):
            return
        if seconds <= 0:
            return
        self.timer = threading.Timer(seconds, self._timed_out)
        self.timer.daemon = True
        self.timer.start()

    def _timed_out(self) -> None:
        error = CustomResourceError(
            f"the handler did not finish within the function's timeout (answered "
            f"{TIMEOUT_MARGIN_SECONDS} s before it)"
        )
        LOG.error("%s", error)
        self.answer(_failure(self.request, error), from_timer=True)

    def answer(self, response: Response, from_timer: bool = False) -> None:
        with self.lock:
            if self.sent:
                return
            self.sent = True
        if self.timer is not None and not from_timer:
            self.timer.cancel()
        send(self.event, response, self.context)


def send(event: Mapping[str, Any], response: Response, context: Any = None) -> None:
    """PUT ``response`` to the request's ``ResponseURL``, retrying a few times.

    Never raises: a response that cannot be sent is logged.
    """
    url = str(event.get("ResponseURL") or "")
    if not url:
        LOG.info(
            "no ResponseURL; result %s (physical id %s, Data keys %s)",
            response.status,
            response.physical_id,
            sorted(str(key) for key in response.data),
        )
        return
    if not url.lower().startswith("https://"):
        LOG.error("refusing a ResponseURL that is not https")
        return
    reason = response.reason
    stream = getattr(context, "log_stream_name", None) if context is not None else None
    if stream:
        reason = f"{reason} (log stream {stream})"
    if len(reason) > MAX_REASON:
        reason = reason[: MAX_REASON - 3] + "..."
    body = json.dumps(
        {
            "Status": response.status,
            "Reason": reason,
            "PhysicalResourceId": response.physical_id,
            "StackId": event.get("StackId"),
            "RequestId": event.get("RequestId"),
            "LogicalResourceId": event.get("LogicalResourceId"),
            "NoEcho": response.no_echo,
            "Data": response.data,
        },
        default=str,
    ).encode()
    # An empty Content-Type: the pre-signed URL is signed without one.
    request = urllib.request.Request(  # nosec B310 - https only, checked above
        url,
        data=body,
        method="PUT",
        headers={"Content-Type": "", "Content-Length": str(len(body))},
    )
    for attempt in range(RESPONSE_ATTEMPTS):
        try:
            with urllib.request.urlopen(  # nosec B310 - https only, checked above
                request, timeout=RESPONSE_TIMEOUT_SECONDS
            ) as reply:
                LOG.info("response sent: %s %s", response.status, reply.status)
                return
        except Exception as error:  # noqa: BLE001 - send never raises
            LOG.warning(
                "sending the response failed (attempt %s): %r", attempt + 1, error
            )
            if attempt + 1 < RESPONSE_ATTEMPTS:
                time.sleep(2**attempt)
    LOG.error("could not send the response to CloudFormation")


def answer_delete(
    event: Mapping[str, Any],
    context: Any,
    *,
    destroy: Optional[Callback] = None,
    remove_created: Any = SAME_AS_DESTROY,
    update_cleanup: DeleteAction = DeleteAction.DESTROY_UNLESS_RENAMED,
) -> bool:
    """For a handler that dispatches Create and Update itself (``crhelper``): answer a
    Delete under the contract and return ``True``; return ``False`` for anything else.
    """
    if not (is_custom_resource_event(event) and event.get("RequestType") == "Delete"):
        return False

    def _not_a_create(request: Request) -> Optional[Created]:
        raise CustomResourceError("answer_delete handles a Delete only")

    run(
        event,
        context,
        create=_not_a_create,
        destroy=destroy,
        remove_created=remove_created,
        update_cleanup=update_cleanup,
    )
    return True
