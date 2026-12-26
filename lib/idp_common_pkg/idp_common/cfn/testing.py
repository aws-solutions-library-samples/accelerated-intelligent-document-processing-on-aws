# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Test support for handlers built on :mod:`idp_common.cfn.custom_resource`.

Every handler's suite tests its Delete in each row of the contract's table and its
Create's adoption. :class:`Harness` gives those tests a stack status of their choosing
without a CloudFormation call, and records the one response the handler sends.
:data:`DELETE_ROWS` is the table's rows, so a suite parametrizes over it rather than
restating the statuses.

A handler that passes neither ``destroy`` nor ``remove_created`` is the exception:
:func:`~idp_common.cfn.custom_resource.run` answers its Delete before reading the
stack status, so every row runs the same lines. Its suite may run one row and assert
that the status was never read, which holds for every row at once
(``DELETE_ROW`` in ``tests/unit/test_testset_deployers.py``).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from idp_common.cfn import custom_resource as cr

STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/test-stack/0f0e0d0c"  # arn-partition-ok: a test fixture
TERRAFORM_STACK_ID = "arn:aws:cloudformation:us-east-1:123456789012:stack/test-stack/terraform"  # arn-partition-ok: a test fixture

#: ``(stack status, stack id, the kind it is classified as)``, one per row of the
#: contract's table, including both rollback statuses (the one rollback Deletes arrive
#: in, and the one a handler must not key on alone), the Terraform bridge, and a status
#: that cannot be reached (a refused read is classified as an update rollback).
DELETE_ROWS: Tuple[Tuple[Optional[str], str, cr.DeleteKind], ...] = (
    ("DELETE_IN_PROGRESS", STACK_ID, cr.DeleteKind.STACK_DELETE),
    ("ROLLBACK_IN_PROGRESS", STACK_ID, cr.DeleteKind.CREATE_ROLLBACK),
    (
        "UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS",
        STACK_ID,
        cr.DeleteKind.UPDATE_ROLLBACK,
    ),
    ("UPDATE_ROLLBACK_IN_PROGRESS", STACK_ID, cr.DeleteKind.UPDATE_ROLLBACK),
    ("UPDATE_COMPLETE_CLEANUP_IN_PROGRESS", STACK_ID, cr.DeleteKind.UPDATE_CLEANUP),
    (None, TERRAFORM_STACK_ID, cr.DeleteKind.TERRAFORM),
    (None, STACK_ID, cr.DeleteKind.UNKNOWN),
)


def row_id(row: Tuple[Optional[str], str, cr.DeleteKind]) -> str:
    """A readable pytest id for a row of :data:`DELETE_ROWS`."""
    return row[2].value if row[0] is None else row[0]


def event(
    request_type: str,
    properties: Optional[Mapping[str, Any]] = None,
    *,
    physical_id: Optional[str] = None,
    old_properties: Optional[Mapping[str, Any]] = None,
    logical_id: str = "Resource",
    stack_id: str = STACK_ID,
    resource_type: str = "Custom::Test",
) -> Dict[str, Any]:
    """A custom-resource request as CloudFormation sends it."""
    built: Dict[str, Any] = {
        "RequestType": request_type,
        "ServiceToken": "arn:aws:lambda:us-east-1:123456789012:function:handler",  # arn-partition-ok: a test fixture
        "ResponseURL": "https://cloudformation-custom-resource-response.example/r",
        "StackId": stack_id,
        "RequestId": f"request-{request_type.lower()}",
        "LogicalResourceId": logical_id,
        "ResourceType": resource_type,
        "ResourceProperties": dict(properties or {}),
    }
    if physical_id is not None:
        built["PhysicalResourceId"] = physical_id
    if old_properties is not None:
        built["OldResourceProperties"] = dict(old_properties)
    return built


def resource(
    logical_id: str,
    resource_type: str,
    status: str = "UPDATE_COMPLETE",
    physical_id: str = "",
) -> Dict[str, Any]:
    """One ``ListStackResources`` summary, for :class:`Harness`'s ``resources``."""
    return {
        "LogicalResourceId": logical_id,
        "PhysicalResourceId": physical_id or f"{logical_id}-id",
        "ResourceType": resource_type,
        "ResourceStatus": status,
    }


#: ``(the stack's resources, the classification)`` for a Delete of ``Resource`` of
#: type ``Custom::Test`` in UPDATE_COMPLETE_CLEANUP_IN_PROGRESS.
CLEANUP_ROWS: Tuple[Tuple[Optional[List[Dict[str, Any]]], cr.Cleanup], ...] = (
    ([resource("Resource", "Custom::Test", physical_id="new-id")], cr.Cleanup.REPLACED),
    ([resource("ResourceG2", "Custom::Test")], cr.Cleanup.RENAMED),
    ([resource("Other", "Custom::Other")], cr.Cleanup.REMOVED),
    (None, cr.Cleanup.UNKNOWN),
)


def adopted_id(base: str) -> str:
    """The physical id a Create that adopted ``base`` reports."""
    return cr.physical_id_with(base, adopted=True)


class Harness:
    """A stack status of the test's choosing, and the responses a handler sends.

    ``status`` is what ``DescribeStacks`` would report; ``None`` stands for a status
    that cannot be reached (a refused one is a rollback, see ``status_denied``).
    Pass ``monkeypatch`` from pytest.
    """

    def __init__(
        self,
        monkeypatch: Any,
        status: Optional[str] = None,
        resources: Optional[List[Dict[str, Any]]] = None,
    ):
        self.status = status
        #: What ``ListStackResources`` would report (summaries); ``None`` is unreadable.
        self.resources = resources
        self.responses: List[cr.Response] = []
        self.status_reads = 0

        def _status(_event: Mapping[str, Any]) -> Optional[str]:
            self.status_reads += 1
            if cr.is_terraform(_event):
                return None
            return self.status

        def _send(
            _event: Mapping[str, Any], response: cr.Response, _context: Any = None
        ) -> None:
            self.responses.append(response)

        def _resources(_event: Mapping[str, Any]) -> Optional[List[Dict[str, Any]]]:
            return None if self.resources is None else list(self.resources)

        monkeypatch.setattr(cr, "stack_status", _status)
        monkeypatch.setattr(cr, "stack_resources", _resources)
        monkeypatch.setattr(cr, "send", _send)

    def invoke(
        self, handler: Callable[[Dict[str, Any], Any], Any], request: Dict[str, Any]
    ) -> cr.Response:
        """Run ``handler`` on ``request`` and return the single response it sent."""
        before = len(self.responses)
        handler(request, None)
        sent = self.responses[before:]
        assert len(sent) == 1, f"expected exactly one response, got {len(sent)}"
        return sent[0]


def expected_action(
    kind: cr.DeleteKind,
    adopted: bool,
    update_cleanup: cr.DeleteAction = cr.DeleteAction.DESTROY_UNLESS_RENAMED,
    cleanup: Optional[cr.Cleanup] = None,
) -> cr.DeleteAction:
    """What the contract's table says a Delete of this kind does.

    Written out from the design's table rather than by calling
    :func:`custom_resource.delete_action`, so a test that compares the two is not
    comparing the function with itself.
    """
    destroy, keep, remove = (
        cr.DeleteAction.DESTROY,
        cr.DeleteAction.KEEP,
        cr.DeleteAction.REMOVE_CREATED,
    )
    if update_cleanup is cr.DeleteAction.DESTROY_UNLESS_RENAMED:
        # Only a replacement or a removal destroys; a rename or an unreadable list keeps.
        update_cleanup = (
            destroy if cleanup in (cr.Cleanup.REPLACED, cr.Cleanup.REMOVED) else keep
        )
    table = {
        cr.DeleteKind.STACK_DELETE: (destroy, destroy),
        cr.DeleteKind.CREATE_ROLLBACK: (keep, destroy),
        cr.DeleteKind.UPDATE_ROLLBACK: (keep, remove),
        cr.DeleteKind.UPDATE_CLEANUP: (update_cleanup, update_cleanup),
        cr.DeleteKind.TERRAFORM: (destroy, destroy),
        cr.DeleteKind.UNKNOWN: (keep, keep),
    }
    when_adopted, when_created = table[kind]
    return when_adopted if adopted else when_created
