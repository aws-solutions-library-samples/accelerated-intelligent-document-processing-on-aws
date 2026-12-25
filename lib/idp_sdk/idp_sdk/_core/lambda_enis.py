# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Remove the Lambda network interfaces a CloudFormation stack delete leaves behind.

With ``DeployInVPC=true`` every function of the solution is in the VPC (#2572).
Lambda gives the functions on the same subnets and security groups one shared
Hyperplane network interface per subnet, and deletes it some time after the last
of those functions is gone (up to 20 minutes, according to the Lambda Developer
Guide), with the permissions of the execution role of the function that created
it, the one its description names (``AWS Lambda VPC ENI-<function>``). If that
role is gone by then, the interface is left as an orphaned interface: type
``interface``, status ``available``. It keeps an address in its subnet and keeps
the subnet and the security group from being deleted, and nothing removes it
(#3071).

CloudFormation waits for the release only while it deletes the last function
using an interface (20 minutes for the image bootstrap function in a live delete
in December 2026), and deletes that function's role afterwards; every other role
goes seconds after its function. So an interface is left behind when the
function that created it went first: replaced or removed by an earlier update
while the other functions kept using its interface, or deleted in the same
delete while another function still used it.

The template cannot keep the roles long enough itself. CloudFormation has no
resource that waits on delete (``AWS::CloudFormation::WaitCondition`` waits only
on create), so a wait would be a Lambda-backed custom resource. That function
would be in the VPC too, since every function is and an account can require it
with the ``lambda:VpcIds`` condition key, so it would use the same interfaces:
they cannot be released until it is deleted, and its role goes with it. The
Terraform module waits with a ``time_sleep`` instead (#3044).

So ``idp-cli delete`` removes them once the stack is gone.
:func:`stack_functions` reads the name of every Lambda function the stack and
its nested stacks hold, or held before an update replaced it, **before** the
delete, and :func:`release_stack_enis` then deletes each interface whose
description names one of those functions exactly once it is ``available``,
waiting for those still attached to come free. Nothing is selected
by a name prefix, so the interfaces of a stack whose name starts with this one's
are never touched, and an interface still attached is never forced.

It never raises: what it cannot do is logged and returned as a finding, and the
stack delete is not affected.

For a stack already deleted some other way (from the console, without
``--wait``, or before this existed), ``idp-cli remove-deleted-stack-resources``
applies the same rule: ``cleanup_lambda_enis`` in ``cleanup_orphaned.py`` reads
each deleted stack's functions with :func:`stack_functions` by the stack's id,
which CloudFormation answers for about 90 days, and matches the Region's
interfaces (:func:`lambda_interfaces`) against them exactly.

The integration-test harness has the same sweep, with the same description
pattern and bounds, in ``scripts/sdlc/teardown_sweeps.py`` (``sweep_lambda_enis``),
which does not depend on this package; fix both copies together.
``test_lambda_enis_after_delete.py`` holds the pattern and the bounds equal. The
two apply the same rule (delete each matching interface that is ``available``)
but are handed different function lists: the harness's ``record_stack`` records
only the functions the stack still holds, while :func:`stack_functions` also
reads the stacks' events for functions an earlier update replaced, so the
harness copy alone does not find an interface named for one of those (its
teardown runs ``idp-cli delete --wait`` first, which does). Both report a
refused delete once rather than on every poll. They differ in how they report
what is still attached: this copy reports every interface still attached at the
deadline in the same
warning, since it has no later sweep to hand it to; the harness can hand an
interface Lambda is still releasing to a later sweep, and reports any other
separately.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Lambda's description of a VPC network interface it created for a function:
#: the function name, optionally followed by a UUID (the same pattern as
#: ``LAMBDA_ENI_DESCRIPTION_RE`` in ``scripts/sdlc/teardown_sweeps.py``).
DESCRIPTION_RE = re.compile(
    r"^AWS Lambda VPC ENI-(?P<function>.+?)"
    r"(?:-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$"
)
DESCRIPTION_FILTER = "AWS Lambda VPC ENI-*"

#: The Lambda Developer Guide's bound on releasing a Hyperplane interface (20
#: minutes) plus a margin: in a destroy measured in December 2026 Lambda started
#: deleting the interfaces 19 minutes after the last function was deleted.
DEFAULT_WAIT_SECONDS = 25 * 60
POLL_SECONDS = 30


def _stack_resources(cfn: Any, stack: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    kwargs: Dict[str, Any] = {"StackName": stack}
    while True:
        page = cfn.list_stack_resources(**kwargs)
        out += page.get("StackResourceSummaries") or []
        token = page.get("NextToken")
        if not token:
            return out
        kwargs["NextToken"] = token


def _stack_events(cfn: Any, stack: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    kwargs: Dict[str, Any] = {"StackName": stack}
    while True:
        page = cfn.describe_stack_events(**kwargs)
        out += page.get("StackEvents") or []
        token = page.get("NextToken")
        if not token:
            return out
        kwargs["NextToken"] = token


def stack_functions(
    cfn: Any, stack_id: str, seen: Optional[set] = None
) -> Tuple[List[str], List[str]]:
    """The physical names of every Lambda function the stack tree has held.

    That is the functions it holds now and, from its events, every function an
    earlier update replaced or removed, in every nested stack it holds or held:
    an interface is named for the function that created it, which an update can
    replace while the other functions keep using the interface (an upgrade that
    turns the functions into images replaces all of them), and Lambda then
    releases it at the delete with a role that went with that function.

    Call it before the delete, with the stack's id: a deleted nested stack can
    still be read by its id, but the root's resources are the record of which
    stacks were its own. Returns ``(functions, findings)``; a stack whose
    resources or events cannot be read is a finding, and the rest of the tree is
    still read. Never raises.

    ``seen`` holds the ids of stacks already read; pass the same set to several
    calls so that a nested stack reached from one root is not read again (the
    caller of ``remove-deleted-stack-resources`` reads every deleted stack of a
    Region, nested ones included). A stack in it is skipped, and each stack read
    is added to it.
    """
    functions: List[str] = []
    named = set()
    findings: List[str] = []
    pending = [stack_id]
    if seen is None:
        seen = set()

    def _add(kind: Any, physical: str) -> None:
        if not physical:
            return
        if kind == "AWS::CloudFormation::Stack":
            pending.append(physical)
        elif kind == "AWS::Lambda::Function" and physical not in named:
            named.add(physical)
            functions.append(physical)

    while pending:
        stack = pending.pop(0)
        if stack in seen:
            continue
        seen.add(stack)
        try:
            resources = _stack_resources(cfn, stack)
        except Exception as e:  # noqa: BLE001 - reported, the rest is still read
            # A nested stack an update removed is answered for about 90 days.
            # One older than that is gone: not an error, but the functions it
            # held cannot be named, so the finding says what may be missed.
            if stack != stack_id and "does not exist" in str(e):
                findings.append(
                    f"{stack}, a nested stack an earlier update removed, is no "
                    "longer answered for by CloudFormation, so a network interface "
                    "named for one of its functions is not found; see 'Network "
                    "interfaces after a delete' in docs/deployment-private-network.md"
                )
                continue
            findings.append(f"functions of {stack} not read: {e}")
            continue
        for res in resources:
            _add(res.get("ResourceType"), res.get("PhysicalResourceId") or "")
        try:
            events = _stack_events(cfn, stack)
        except Exception as e:  # noqa: BLE001 - the current functions are read
            findings.append(
                f"functions earlier updates of {stack} replaced not read: {e}"
            )
            continue
        for event in events:
            # A stack's own rows name the stack itself, which ``seen`` holds.
            _add(event.get("ResourceType"), event.get("PhysicalResourceId") or "")
    return functions, findings


def lambda_interfaces(ec2: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """Every Lambda network interface in the Region, as ``(function, interface)``.

    ``function`` is the function name the description carries, read with
    :data:`DESCRIPTION_RE`; an interface whose description does not match it is
    left out. Raises what the EC2 call raises.
    """
    out: List[Tuple[str, Dict[str, Any]]] = []
    kwargs: Dict[str, Any] = {
        "Filters": [{"Name": "description", "Values": [DESCRIPTION_FILTER]}]
    }
    while True:
        page = ec2.describe_network_interfaces(**kwargs)
        for eni in page.get("NetworkInterfaces") or []:
            match = DESCRIPTION_RE.match(eni.get("Description") or "")
            if match:
                out.append((match.group("function"), eni))
        token = page.get("NextToken")
        if not token:
            return out
        kwargs["NextToken"] = token


def _named_enis(ec2: Any, functions: Iterable[str]) -> List[Dict[str, Any]]:
    """The Region's Lambda interfaces whose description names one of ``functions``
    exactly."""
    wanted = set(functions)
    return [eni for function, eni in lambda_interfaces(ec2) if function in wanted]


def release_stack_enis(
    ec2: Any,
    stack_name: str,
    functions: List[str],
    wait_seconds: int = DEFAULT_WAIT_SECONDS,
    poll_seconds: int = POLL_SECONDS,
    sleep: Optional[Callable[[float], None]] = None,
    clock: Optional[Callable[[], float]] = None,
    held_by_stack: Optional[str] = None,
) -> List[str]:
    """Delete the ``available`` network interfaces of ``functions``, waiting up to
    ``wait_seconds`` for those still attached to come free.

    ``held_by_stack`` is the final status of a delete that did not complete: the
    interfaces still attached are then reported as held by the stack's own
    functions, which is why they are attached, rather than as shared.

    Call it once the stack is deleted. An interface Lambda is still releasing is
    attached (``in-use``) until Lambda detaches it; it is never forced, and one
    still attached at the deadline is a finding, as is an interface that would
    not delete. ``wait_seconds=0`` makes one pass. Returns the findings, each
    also logged. Never raises.
    """
    if not functions:
        return []
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + wait_seconds
    findings: List[str] = []
    deleted: List[str] = []
    refused = set()
    announced = False
    while True:
        try:
            enis = _named_enis(ec2, functions)
        except Exception as e:  # noqa: BLE001 - reported, the delete is done
            finding = f"network interfaces of {stack_name}'s functions not read: {e}"
            logger.warning(finding)
            return findings + [finding]
        attached = []
        for eni in enis:
            eni_id = eni.get("NetworkInterfaceId") or ""
            if eni.get("Status") != "available":
                attached.append(eni)
                continue
            try:
                ec2.delete_network_interface(NetworkInterfaceId=eni_id)
            except Exception as e:  # noqa: BLE001 - reported per interface
                if "InvalidNetworkInterfaceID.NotFound" in str(e):
                    continue  # Lambda deleted it first
                if eni_id not in refused:
                    refused.add(eni_id)
                    finding = f"network interface {eni_id} not deleted: {e}"
                    logger.warning(finding)
                    findings.append(finding)
                continue
            deleted.append(eni_id)
            logger.info(
                f"Deleted the network interface Lambda left behind: {eni_id} "
                f"({eni.get('Description')})"
            )
        if not attached or clock() >= deadline:
            break
        if not announced:
            logger.info(
                f"Waiting up to {wait_seconds // 60} minutes for Lambda to release "
                f"{len(attached)} network interface(s) of {stack_name}'s functions "
                "in the VPC, so that none is left behind"
            )
            announced = True
        sleep(poll_seconds)
    if attached and held_by_stack:
        ids = ", ".join(sorted(e.get("NetworkInterfaceId") or "" for e in attached))
        finding = (
            f"the delete of {stack_name} ended {held_by_stack}, so the functions it "
            f"still holds keep their network interface(s), which were not deleted: "
            f"{ids}. Delete the stack again once it can complete, with --wait, and "
            "they are removed then"
        )
        logger.warning(finding)
        findings.append(finding)
    elif attached:
        ids = ", ".join(sorted(e.get("NetworkInterfaceId") or "" for e in attached))
        finding = (
            f"network interface(s) of {stack_name}'s functions still attached after "
            f"{wait_seconds // 60} minutes, so not deleted: {ids}. An interface is "
            "shared by every function in the account on the same subnet and "
            "security groups, so one another deployment's functions still use stays "
            "attached until they are gone too; see 'Network interfaces after a "
            "delete' in docs/deployment-private-network.md"
        )
        logger.warning(finding)
        findings.append(finding)
    if deleted:
        logger.info(
            f"Deleted {len(deleted)} network interface(s) of {stack_name}'s functions"
        )
    return findings
