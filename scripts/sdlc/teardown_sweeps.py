# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What a CloudFormation stack delete leaves behind, removed once the stack is gone.

Shared by every live-test driver that deletes an IDP stack it deployed: the
integration run, the deploy-variant stack tests and the template-transform tests
(through ``codebuild_deployment.cleanup_stack``) and the Continuum run
(``continuum_pentest.teardown``). Two kinds of resource outlive a successful
stack delete:

* **The Knowledge Base helper roles.** ``nested/bedrockkb/template.yaml`` declares
  ``StartIngestionJobFunctionRole`` and ``DataSourceSchedulerRole``
  ``DeletionPolicy: Retain``, so that deleting the stack does not need the
  deployer's ``iam:DeleteRole`` (issue #315). That policy stays as it is; a test
  driver, which does hold ``iam:DeleteRole``, deletes the two roles afterwards.
* **Lambda VPC network interfaces.** A VPC-attached function's ENIs can stay in
  ``available`` state after the function is deleted, and they hold their subnets
  and security group.

Both are selected by **this stack's own records**, read before the delete by
:func:`record_stack`: the physical ids of the retained roles, and the names of the
stack's Lambda functions, which Lambda writes into each ENI's description. Nothing
is selected by a name prefix, so a same-prefixed stack of another run, or another
product's resources in the account, cannot be reached. The roles are deleted only
once every recorded stack id (the root and each nested stack) reads
``DELETE_COMPLETE``.

One thing has to happen **before** the delete rather than after it: a stack's Glue
crawler (``DocumentSectionsCrawler`` in ``template.yaml``, scheduled daily) cannot
be deleted while it is running, so a delete that starts during a scheduled crawl
fails (issue #2742). :func:`stop_crawlers` stops each running crawler the record
names and waits, for a bounded time, until each is ``READY``. It never raises and
its findings are only logged, so a crawler that will not stop cannot keep the
delete from being attempted.

The clients are passed in and only boto3's method names are used, so the module
has no dependency of its own: ``codebuild_deployment`` hands it boto3 clients and
``continuum_pentest`` hands it adapters over the AWS CLI.

:func:`wait_for_stack_delete` answers the question everything after a delete
depends on: did the stack actually reach ``DELETE_COMPLETE``? A test stack is
deleted through the CloudFormation service role its ``<stack>-iam`` stack holds,
so that stack may go only once the answer is yes; deleting it while the main
stack is still deleting, or after the main delete failed, leaves the main stack
``DELETE_FAILED`` with no role a retry can use (issue #2753).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

#: The logical ids of the IAM roles an IDP stack keeps on deletion. Held equal to
#: the set of `AWS::IAM::Role` resources with `DeletionPolicy: Retain` across the
#: product templates by test_teardown_sweeps.py, so a role retained later is either
#: added here or fails that test.
RETAINED_ROLE_LOGICAL_IDS = frozenset(
    {"StartIngestionJobFunctionRole", "DataSourceSchedulerRole"}
)

#: Lambda's description of a VPC network interface it created for a function:
#: the function name, optionally followed by a UUID. The UUID is not always
#: there: a Terraform VPC deployment's ImageBootstrapFunction interfaces read
#: ``AWS Lambda VPC ENI-<function name>`` and nothing more (us-west-2,
#: 2026-12-22), and a pattern that required it matched none of them, so the
#: sweep reported a clean teardown with both still attached.
LAMBDA_ENI_DESCRIPTION_RE = re.compile(
    r"^AWS Lambda VPC ENI-(?P<function>.+?)"
    r"(?:-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$"
)

#: How long Lambda takes to delete a function's Hyperplane ENI. The Lambda
#: Developer Guide ("Understanding Hyperplane Elastic Network Interfaces"): "When
#: you update a function to remove its VPC configuration, Lambda requires up to 20
#: minutes to delete the attached Hyperplane ENI", and it deletes one only once no
#: other function uses it. Deleting the function is the same release.
LAMBDA_ENI_RELEASE_SECONDS = 20 * 60
#: Polling slack on top of the documented bound, so an interface released at the
#: twentieth minute is still seen released rather than reported.
ENI_RELEASE_MARGIN_SECONDS = 5 * 60
#: How long the ENI sweep waits for a recorded function's interfaces to detach.
DEFAULT_ENI_WAIT_SECONDS = LAMBDA_ENI_RELEASE_SECONDS + ENI_RELEASE_MARGIN_SECONDS
ENI_POLL_SECONDS = 30

#: The interface type EC2 reports for an ENI Lambda manages. The same guide names
#: two states of a Lambda ENI, both with an ``AWS Lambda VPC ENI-`` description:
#: one Lambda still manages (type ``lambda``) and an orphaned one Lambda could not
#: clean up, typically because the function's execution role was deleted first,
#: whose type has changed to ``interface`` and which "you can delete manually".
LAMBDA_ENI_INTERFACE_TYPE = "lambda"
ORPHANED_LAMBDA_ENI_INTERFACE_TYPE = "interface"

#: How long :func:`stop_crawlers` waits for a stopped crawler to reach READY. A
#: crawler finishes its current step before it stops, which takes minutes.
DEFAULT_CRAWLER_WAIT_SECONDS = 600
CRAWLER_POLL_SECONDS = 15

#: StopCrawler's answers that mean there is nothing to stop: the crawler finished
#: between the read and the stop, or a stop is already under way. Either way the
#: wait that follows decides.
CRAWLER_NOTHING_TO_STOP_CODES = frozenset(
    {"CrawlerNotRunningException", "CrawlerStoppingException"}
)


@dataclass
class StackRecord:
    """What a stack's teardown sweep needs, read while the stack still exists."""

    stack_name: str
    #: The root stack's id first, then every nested stack's.
    stack_ids: List[str] = field(default_factory=list)
    #: Physical names of the retained roles (RETAINED_ROLE_LOGICAL_IDS).
    retained_roles: List[str] = field(default_factory=list)
    #: Physical names of every Lambda function in the stack tree.
    functions: List[str] = field(default_factory=list)
    #: Names of every Glue crawler in the stack tree (stopped before the delete).
    crawlers: List[str] = field(default_factory=list)
    #: True when the stack did not exist, so there is nothing to sweep.
    absent: bool = False


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or "")


def _is_stack_absent(exc: BaseException) -> bool:
    """CloudFormation answers a stack that does not exist with ValidationError."""
    return _error_code(exc) == "ValidationError" or "does not exist" in str(exc)


def _is_no_such_entity(exc: BaseException) -> bool:
    return _error_code(exc) == "NoSuchEntity" or "NoSuchEntity" in str(exc)


def _stack_resources(cf: Any, stack: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    kwargs: Dict[str, Any] = {"StackName": stack}
    while True:
        page = cf.list_stack_resources(**kwargs)
        out += page.get("StackResourceSummaries") or []
        token = page.get("NextToken")
        if not token:
            return out
        kwargs["NextToken"] = token


def record_stack(cf: Any, stack_name: str) -> StackRecord:
    """Read the stack tree's ids, retained roles, functions and Glue crawlers
    BEFORE the delete.

    The crawlers are needed before the delete itself, to stop them
    (:func:`stop_crawlers`). Afterwards the stack's resource list is the only
    record of which roles and functions were its own, and a deleted stack can be
    read only by its id, which is therefore recorded too. Raises on anything but a stack that does not exist,
    which returns ``absent=True``: the caller decides what an unreadable record
    means, and must not read it as "nothing to sweep".
    """
    record = StackRecord(stack_name=stack_name)
    try:
        stacks = cf.describe_stacks(StackName=stack_name).get("Stacks") or []
    except Exception as e:  # noqa: BLE001 - only an absent stack is answered here
        if _is_stack_absent(e):
            record.absent = True
            return record
        raise
    if not stacks or stacks[0].get("StackStatus") == "DELETE_COMPLETE":
        record.absent = True
        return record
    pending = [stacks[0].get("StackId") or stack_name]
    while pending:
        stack_id = pending.pop(0)
        record.stack_ids.append(stack_id)
        for res in _stack_resources(cf, stack_id):
            kind = res.get("ResourceType")
            physical = res.get("PhysicalResourceId") or ""
            if not physical:
                continue
            if kind == "AWS::CloudFormation::Stack":
                pending.append(physical)
            elif (
                kind == "AWS::IAM::Role"
                and res.get("LogicalResourceId") in RETAINED_ROLE_LOGICAL_IDS
            ):
                record.retained_roles.append(physical)
            elif kind == "AWS::Lambda::Function":
                record.functions.append(physical)
            elif kind == "AWS::Glue::Crawler":
                # A crawler's physical id is its name.
                record.crawlers.append(physical)
    return record


def _crawler_state(glue: Any, name: str) -> Optional[str]:
    """The crawler's State (READY, RUNNING or STOPPING), None when it is gone."""
    try:
        crawler = glue.get_crawler(Name=name).get("Crawler") or {}
    except Exception as e:  # noqa: BLE001 - only an absent crawler is answered here
        if _error_code(e) == "EntityNotFoundException" or (
            "EntityNotFoundException" in str(e)
        ):
            return None
        raise
    # A crawler with no State reported is not one there is anything to wait for.
    return str(crawler.get("State") or "READY")


#: GetCrawler answers worth reading again within the wait: throttles and service
#: faults. Any other answer with a code (``AccessDeniedException``, say) will not
#: change by waiting, so it is reported at once and the delete goes ahead (#2981).
_TRANSIENT_READ_CODES = (
    "ThrottlingException",
    "Throttling",
    "TooManyRequestsException",
    "InternalServiceException",
    "InternalFailure",
    "ServiceUnavailable",
    "ServiceUnavailableException",
    "OperationTimeoutException",
    "RequestTimeout",
    "RequestTimeoutException",
)
#: How an error that carries its code only in its message reads as permanent.
_PERMANENT_READ_HINTS = (
    "AccessDenied",
    "UnauthorizedOperation",
    "InvalidInputException",
    "ValidationException",
)


def _read_is_transient(exc: BaseException) -> bool:
    """Whether a failed GetCrawler is worth reading again: a throttle or service
    fault, or an error with no code (a connection error, a timeout)."""
    code = _error_code(exc)
    if code:
        return code in _TRANSIENT_READ_CODES
    text = str(exc)
    if any(c in text for c in _TRANSIENT_READ_CODES):
        return True
    return not any(h in text for h in _PERMANENT_READ_HINTS)


def _is_tolerated_stop_error(exc: BaseException) -> bool:
    code = _error_code(exc)
    if code:
        return code in CRAWLER_NOTHING_TO_STOP_CODES
    # The CLI adapter's errors carry the code only in their message.
    return any(c in str(exc) for c in CRAWLER_NOTHING_TO_STOP_CODES)


# The product copy of this logic, with the same bounds and tolerated answers, is
# idp_sdk/_core/glue_crawlers.py, which idp-cli delete uses (#2774); fix both together.
def stop_crawlers(
    glue: Any,
    crawlers: List[str],
    stack_name: str,
    log: Callable[[str], None] = print,
    wait_seconds: int = DEFAULT_CRAWLER_WAIT_SECONDS,
    poll_seconds: int = CRAWLER_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> List[str]:
    """Stop each RUNNING crawler and wait until every one is READY. Never raises.

    Call it before deleting the stack that owns ``crawlers``: CloudFormation
    cannot delete a running crawler. Every crawler is stopped first and then all
    are waited on together, so several stacks' crawlers cost one wait. A crawler
    already READY, or gone, needs nothing, and one whose state cannot be read at
    first is read again during the wait and stopped then if it is running. Returns
    findings (a stop that was refused, a crawler not READY by the deadline,
    including one whose state could still not be read by then), each also logged;
    the caller attempts the delete regardless.
    """
    findings: List[str] = []
    waiting: List[str] = []
    # Crawlers whose state has not been read yet. A failed first read (a
    # throttle, most likely) says nothing about the crawler, so it is read again
    # during the wait and stopped then if it is running, rather than dropped (#2981).
    unread: set = set()

    def _stop(name: str) -> None:
        try:
            glue.stop_crawler(Name=name)
            log(f"[{stack_name}] stopping running Glue crawler {name}")
        except Exception as e:  # noqa: BLE001 - tolerated or reported
            if not _is_tolerated_stop_error(e):
                raise

    for name in sorted(set(crawlers)):
        try:
            state = _crawler_state(glue, name)
        except Exception as e:  # noqa: BLE001 - read again, or reported
            if not _read_is_transient(e):
                findings.append(f"Glue crawler {name} not stopped: {e}")
                continue
            unread.add(name)
            waiting.append(name)
            continue
        if state is None or state == "READY":
            continue
        if state == "RUNNING":
            try:
                _stop(name)
            except Exception as e:  # noqa: BLE001 - reported per crawler
                findings.append(f"Glue crawler {name} not stopped: {e}")
                continue
        waiting.append(name)
    deadline = clock() + wait_seconds
    stopped: List[str] = []
    while waiting:
        pending = []
        for name in waiting:
            try:
                state = _crawler_state(glue, name)
            except Exception as e:  # noqa: BLE001 - polled again until the deadline
                # A failed read (a throttle, most likely) says nothing about the
                # crawler, so it stays waited for; only the deadline reports it.
                pending.append((name, f"state unreadable: {e}"))
                continue
            if name in unread:
                unread.discard(name)
                if state == "RUNNING":
                    try:
                        _stop(name)
                    except Exception as e:  # noqa: BLE001 - reported per crawler
                        findings.append(f"Glue crawler {name} not stopped: {e}")
                        continue
            if state is None or state == "READY":
                stopped.append(name)
            else:
                pending.append((name, state))
        if not pending:
            break
        if clock() >= deadline:
            findings.append(
                f"Glue crawler(s) of {stack_name} not READY after {wait_seconds}s: "
                + ", ".join(f"{n} ({s})" for n, s in pending)
            )
            break
        waiting = [n for n, _s in pending]
        sleep(poll_seconds)
    if stopped:
        log(f"[{stack_name}] Glue crawler(s) READY: {', '.join(sorted(stopped))}")
    for finding in findings:
        log(f"[{stack_name}] ⚠️ {finding}; the delete is attempted anyway")
    return findings


def stop_stack_crawlers(
    cf: Any, glue: Any, stack_name: str, log: Callable[[str], None] = print, **wait: Any
) -> List[str]:
    """:func:`record_stack`, then :func:`stop_crawlers` on its crawlers. Never raises.

    For a caller that has no record of its own. ``wait`` is passed through.
    """
    try:
        record = record_stack(cf, stack_name)
    except Exception as e:  # noqa: BLE001 - logged; the delete goes ahead
        finding = f"Glue crawlers not read, so none was stopped: {e}"
        log(f"[{stack_name}] ⚠️ {finding}; the delete is attempted anyway")
        return [finding]
    if record.absent:
        return []
    return stop_crawlers(glue, record.crawlers, stack_name, log=log, **wait)


def _stacks_still_standing(cf: Any, record: StackRecord) -> List[str]:
    """Each recorded stack id not yet DELETE_COMPLETE, with its status."""
    standing = []
    for stack_id in record.stack_ids:
        try:
            stacks = cf.describe_stacks(StackName=stack_id).get("Stacks") or []
        except Exception as e:  # noqa: BLE001 - absent is gone; anything else is unknown
            if _is_stack_absent(e):
                continue
            standing.append(f"{stack_id} (status unreadable: {e})")
            continue
        status = stacks[0].get("StackStatus") if stacks else "DELETE_COMPLETE"
        if status != "DELETE_COMPLETE":
            standing.append(f"{stack_id} ({status})")
    return standing


def delete_role(iam: Any, role_name: str) -> bool:
    """Strip a role's attachments and delete it. False when it was already gone."""
    try:
        attached = iam.list_attached_role_policies(RoleName=role_name)
    except Exception as e:  # noqa: BLE001
        if _is_no_such_entity(e):
            return False
        raise
    for policy in attached.get("AttachedPolicies") or []:
        iam.detach_role_policy(RoleName=role_name, PolicyArn=policy["PolicyArn"])
    for name in iam.list_role_policies(RoleName=role_name).get("PolicyNames") or []:
        iam.delete_role_policy(RoleName=role_name, PolicyName=name)
    profiles = iam.list_instance_profiles_for_role(RoleName=role_name)
    for profile in profiles.get("InstanceProfiles") or []:
        iam.remove_role_from_instance_profile(
            InstanceProfileName=profile["InstanceProfileName"], RoleName=role_name
        )
    iam.delete_role(RoleName=role_name)
    return True


def sweep_retained_roles(
    record: StackRecord, cf: Any, iam: Any, log: Callable[[str], None] = print
) -> List[str]:
    """Delete the stack's retained roles once the whole stack tree is gone.

    Returns findings: a role that would not delete, or roles left because a
    recorded stack is still standing (a standing stack still owns them).
    """
    if not record.retained_roles:
        return []
    standing = _stacks_still_standing(cf, record)
    if standing:
        return [
            f"retained roles of {record.stack_name} kept, because the stack is not "
            f"deleted: {', '.join(standing)}; roles: "
            f"{', '.join(sorted(record.retained_roles))}"
        ]
    findings = []
    for role in sorted(record.retained_roles):
        try:
            if delete_role(iam, role):
                log(f"[{record.stack_name}] ✅ Deleted retained role: {role}")
        except Exception as e:  # noqa: BLE001 - reported per role
            findings.append(f"retained role {role} not deleted: {e}")
    return findings


def _lambda_enis(ec2: Any, functions: List[str]) -> List[Dict[str, Any]]:
    """The account's Lambda ENIs whose description names one of ``functions``."""
    wanted = set(functions)
    out = []
    kwargs: Dict[str, Any] = {
        "Filters": [{"Name": "description", "Values": ["AWS Lambda VPC ENI-*"]}]
    }
    while True:
        page = ec2.describe_network_interfaces(**kwargs)
        for eni in page.get("NetworkInterfaces") or []:
            match = LAMBDA_ENI_DESCRIPTION_RE.match(eni.get("Description") or "")
            if match and match.group("function") in wanted:
                out.append(eni)
        token = page.get("NextToken")
        if not token:
            return out
        kwargs["NextToken"] = token


def lambda_manages(eni: Dict[str, Any]) -> bool:
    """Whether ``eni`` is one of Lambda's own interfaces, still being released.

    True for an interface Lambda manages (type ``lambda``) and for an orphaned
    Lambda interface (type ``interface``) that no EC2 instance holds: both are
    interfaces Lambda created, which nothing but Lambda attaches, and which come
    free without anybody detaching them. Anything else that carries a Lambda
    description (attached to an instance, or of another type) is not explained
    by Lambda's release and is reported. The caller has already matched the
    description to one of the run's functions.
    """
    kind = eni.get("InterfaceType") or ""
    if kind == LAMBDA_ENI_INTERFACE_TYPE:
        return True
    attachment = eni.get("Attachment") or {}
    return kind == ORPHANED_LAMBDA_ENI_INTERFACE_TYPE and not attachment.get(
        "InstanceId"
    )


# The product copy of this sweep, with the same description pattern and bounds, is
# idp_sdk/_core/lambda_enis.py, which idp-cli delete uses (#3071); fix both together.
# That copy's function list also holds the functions an earlier update replaced,
# read from the stack's events; record_stack's holds only the current ones.
# cleanup_stack runs `idp-cli delete --wait` first, so this sweep normally finds
# nothing left; with an interface another deployment still uses, both wait in turn.
def sweep_lambda_enis(
    record: StackRecord,
    ec2: Any,
    log: Callable[[str], None] = print,
    wait_seconds: int = DEFAULT_ENI_WAIT_SECONDS,
    poll_seconds: int = ENI_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    deferred: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """Delete the ``available`` Lambda ENIs of this stack's functions.

    An interface still ``in-use`` is waited on for up to ``wait_seconds``, since
    Lambda detaches it on its own after the function is gone; one still attached
    at the deadline is not forced. With ``deferred`` given, each such interface
    that :func:`lambda_manages` is appended to it, as a dict naming the interface,
    for the caller to hand to a later sweep, and is not a finding; every other
    interface still attached is one. Without ``deferred`` every interface still
    attached is a finding. Returns findings.
    """
    if not record.functions:
        return []
    deadline = clock() + wait_seconds
    findings: List[str] = []
    deleted = 0
    # An interface whose delete is refused is still listed on the next poll, so
    # without this each poll repeated the same finding.
    refused = set()
    while True:
        attached = []
        for eni in _lambda_enis(ec2, record.functions):
            eni_id = eni["NetworkInterfaceId"]
            if eni.get("Status") != "available":
                attached.append(eni)
                continue
            try:
                ec2.delete_network_interface(NetworkInterfaceId=eni_id)
                deleted += 1
                log(f"[{record.stack_name}] ✅ Deleted detached Lambda ENI {eni_id}")
            except Exception as e:  # noqa: BLE001 - reported per interface
                if "InvalidNetworkInterfaceID.NotFound" in str(e):
                    continue
                if eni_id not in refused:
                    refused.add(eni_id)
                    findings.append(f"Lambda ENI {eni_id} not deleted: {e}")
        if not attached or clock() >= deadline:
            break
        sleep(poll_seconds)
    releasing = (
        [eni for eni in attached if lambda_manages(eni)] if deferred is not None else []
    )
    unexplained = [eni for eni in attached if eni not in releasing]
    if releasing and deferred is not None:
        deferred.extend(
            {
                "id": eni["NetworkInterfaceId"],
                "description": eni.get("Description") or "",
                "interface_type": eni.get("InterfaceType") or "",
                "status": eni.get("Status") or "",
                "vpc_id": eni.get("VpcId") or "",
                "subnet_id": eni.get("SubnetId") or "",
            }
            for eni in releasing
        )
        log(
            f"[{record.stack_name}] ⏳ Lambda has not released "
            f"{len(releasing)} ENI(s) after {wait_seconds}s: "
            f"{', '.join(sorted(e['NetworkInterfaceId'] for e in releasing))}; "
            "handed to a later sweep"
        )
    if unexplained:
        ids = ", ".join(sorted(e["NetworkInterfaceId"] for e in unexplained))
        if deferred is None:
            findings.append(
                f"Lambda ENI(s) of {record.stack_name} still attached after "
                f"{wait_seconds}s: {ids}"
            )
        else:
            findings.append(
                f"ENI(s) named for {record.stack_name}'s functions still attached "
                f"after {wait_seconds}s and not held by Lambda: {ids}"
            )
    if deleted:
        log(f"[{record.stack_name}] swept {deleted} detached Lambda ENI(s)")
    return findings


def sweep_after_delete(
    record: Optional[StackRecord],
    cf: Any,
    iam: Any,
    ec2: Any,
    log: Callable[[str], None] = print,
    eni_wait_seconds: int = DEFAULT_ENI_WAIT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    deferred_enis: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """Run both sweeps for a stack whose delete has been attempted.

    ``record`` is None when :func:`record_stack` failed; the caller reports that
    failure itself, so nothing is swept and nothing more is said here. Each sweep
    runs whatever the other found, so a failed role delete cannot skip the ENIs.
    ``deferred_enis`` is :func:`sweep_lambda_enis`'s ``deferred``.
    """
    if record is None or record.absent:
        return []
    findings: List[str] = []
    for label, run in (
        ("retained-role sweep", lambda: sweep_retained_roles(record, cf, iam, log)),
        (
            "Lambda ENI sweep",
            lambda: sweep_lambda_enis(
                record,
                ec2,
                log,
                wait_seconds=eni_wait_seconds,
                sleep=sleep,
                deferred=deferred_enis,
            ),
        ),
    ):
        try:
            findings += run()
        except Exception as e:  # noqa: BLE001 - one sweep failing is one finding
            findings.append(f"{label} of {record.stack_name} did not run: {e}")
    return findings


#: How long :func:`wait_for_stack_delete` waits by default for a stack still
#: deleting. The caller has normally waited already (``idp-cli delete --wait``);
#: this bounds the case where that command gave up while CloudFormation went on.
DEFAULT_STACK_DELETE_WAIT_SECONDS = 1800
STACK_DELETE_POLL_SECONDS = 30


@dataclass(frozen=True)
class StackDeleteOutcome:
    """Where a stack delete ended, as CloudFormation reports it."""

    stack_name: str
    #: ``DELETE_COMPLETE`` when the stack is gone (or never existed), else the
    #: last status read, or ``UNKNOWN`` when it could not be read.
    status: str
    #: CloudFormation's StackStatusReason, or why the status was not read.
    reason: str = ""
    #: True when the stack was still in progress (or unreadable) at the deadline.
    timed_out: bool = False
    wait_seconds: int = 0

    @property
    def deleted(self) -> bool:
        return self.status == "DELETE_COMPLETE"

    def finding(self) -> str:
        """The stack, its final status and the reason, for a teardown report."""
        if self.deleted:
            return ""
        text = f"stack {self.stack_name} was not deleted: final status {self.status}"
        if self.timed_out:
            text += f" after waiting {self.wait_seconds}s"
        return text + (f" ({self.reason})" if self.reason else "")


#: Nested stacks followed by :func:`deleted_roles_behind_delete_failure`.
MAX_NESTED_STACK_DEPTH = 5


def _delete_failures(cf: Any, stack: str, depth: int = 0) -> List[tuple]:
    """``(resource type, physical id)`` of every resource that failed to delete in
    ``stack``'s most recent delete, following failed nested stacks into theirs.

    Events are read newest first and stop at the stack's own DELETE_IN_PROGRESS,
    so a failure from an earlier delete attempt is not counted. A nested stack is
    named by its ARN, which reads its events even once it is DELETE_FAILED. A
    failed nested stack whose own events show no failed resource, or one past
    ``MAX_NESTED_STACK_DEPTH``, is returned as itself.
    """
    found: List[tuple] = []
    seen = set()
    token = None
    while True:
        kwargs: Dict[str, Any] = {"StackName": stack}
        if token:
            kwargs["NextToken"] = token
        page = cf.describe_stack_events(**kwargs)
        for event in page.get("StackEvents") or []:
            own = event.get("LogicalResourceId") == event.get("StackName")
            status = event.get("ResourceStatus")
            if own and status == "DELETE_IN_PROGRESS":
                return found
            if own or status != "DELETE_FAILED":
                continue
            kind = str(event.get("ResourceType") or "")
            physical = str(event.get("PhysicalResourceId") or "")
            if (kind, physical) in seen:
                continue
            seen.add((kind, physical))
            if kind == "AWS::CloudFormation::Stack" and physical.startswith("arn:"):
                inner = (
                    _delete_failures(cf, physical, depth + 1)
                    if depth < MAX_NESTED_STACK_DEPTH
                    else []
                )
                # A nested stack whose own events name no failed resource still
                # failed, for a reason this walk cannot see, so it is recorded as
                # itself rather than dropped (#2788): dropping it could leave only
                # role failures and make a retry look safe when it is not.
                found += inner or [(kind, physical)]
            else:
                found.append((kind, physical))
        token = page.get("NextToken")
        if not token:
            return found


def deleted_roles_behind_delete_failure(
    cf: Any, iam: Any, stack_name: str
) -> Optional[List[str]]:
    """The roles, when a DELETE_FAILED stack failed only on IAM roles that are gone.

    CloudFormation's role handler retries its calls while IAM throttles, and a
    retried ``iam:DeleteRolePolicy`` that arrives after the role itself was deleted
    is refused ``AccessDenied`` by a service role whose allow requires the role's
    permissions boundary: a deleted role carries none. The stack ends
    DELETE_FAILED on a role that no longer exists, and deleting it again completes
    (CloudFormation reads the role, finds it gone, and moves on). Returns the role
    names when every resource that failed to delete in the latest attempt, nested
    stacks followed, is an ``AWS::IAM::Role`` that ``GetRole`` reports missing;
    ``None`` otherwise, including when there is no failure to read. Raises only
    what the clients raise, for the caller to treat as "do not retry".
    """
    failures = _delete_failures(cf, stack_name)
    if not failures:
        return None
    roles = []
    for kind, physical in failures:
        if kind != "AWS::IAM::Role" or not physical:
            return None
        try:
            iam.get_role(RoleName=physical)
        except Exception as e:  # noqa: BLE001 - only an absence qualifies
            if _is_no_such_entity(e):
                roles.append(physical)
                continue
            raise
        return None
    return roles


def _is_stack_not_found(exc: BaseException) -> bool:
    """Whether a DescribeStacks failure says the stack does not exist.

    Stricter than :func:`_is_stack_absent`, because reading a stack as gone here
    lets the caller delete the role it deletes through. ValidationError is
    CloudFormation's catch-all 400, so a malformed request carries the same code;
    only the message says the stack is absent. A code other than ValidationError
    is never an absence; an error with no code (the CLI adapter's) is read by its
    message alone.
    """
    code = _error_code(exc)
    return code in ("", "ValidationError") and "does not exist" in str(exc)


def wait_for_stack_delete(
    cf: Any,
    stack_name: str,
    wait_seconds: int = DEFAULT_STACK_DELETE_WAIT_SECONDS,
    poll_seconds: int = STACK_DELETE_POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> StackDeleteOutcome:
    """Wait, for at most ``wait_seconds``, until ``stack_name`` is deleted.

    Call it after the delete was requested. A stack that does not exist, or reads
    ``DELETE_COMPLETE``, is deleted. Any ``*_IN_PROGRESS`` status, or a status that
    could not be read, is polled again until the deadline; any other status
    (``DELETE_FAILED``, or a ``*_COMPLETE`` the delete never reached) is final
    and returned at once. Never raises.
    """
    deadline = clock() + wait_seconds
    while True:
        try:
            stacks = cf.describe_stacks(StackName=stack_name).get("Stacks") or []
        except Exception as e:  # noqa: BLE001 - absent is gone; else unknown, retried
            if _is_stack_not_found(e):
                return StackDeleteOutcome(stack_name, "DELETE_COMPLETE")
            status, reason = "UNKNOWN", f"status not readable: {e}"
        else:
            if not stacks:
                return StackDeleteOutcome(stack_name, "DELETE_COMPLETE")
            status = str(stacks[0].get("StackStatus") or "UNKNOWN")
            reason = str(stacks[0].get("StackStatusReason") or "")
            if status == "DELETE_COMPLETE":
                return StackDeleteOutcome(stack_name, status)
            if status != "UNKNOWN" and not status.endswith("_IN_PROGRESS"):
                return StackDeleteOutcome(stack_name, status, reason)
        if clock() >= deadline:
            return StackDeleteOutcome(
                stack_name, status, reason, timed_out=True, wait_seconds=wait_seconds
            )
        sleep(poll_seconds)
