# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Quiesce a deployment's knowledge base ingestion before it is deleted.

Amazon Bedrock refuses to delete a knowledge base data source while an ingestion job
runs on it ("There is at least one running ingestion job for this data source"). The
document knowledge base starts a job on a schedule (every 30 minutes for the S3 data
source in the main template's default), and before this release its custom resource
drained running jobs *before* the schedule was deleted, so a schedule that fired
between the drain and the data source's delete failed the delete. Measured on a
Terraform delete: the drain found no job at 07:57:28, the schedule started one at
08:00:42, and ``DeleteDataSource`` was refused at 08:02:04; the same delete run again
later succeeded.

:func:`quiesce` closes that window from the outside, for a deployment of any release:
it disables every EventBridge Scheduler schedule of the deployment that starts an
ingestion job, then stops every running job on the deployment's data sources and waits
a bounded time for each to finish. A data source started again by something else (a
sync from the console) during the wait is listed again and stopped too, until the
deadline.

It never raises: what it cannot do is logged and returned as a finding, and the caller
deletes anyway, because a deployment with no running job needs nothing and a delete
that then fails names the data source itself. A disabled schedule is left disabled;
the delete removes it.

:func:`stack_targets` reads the schedules and data sources of a CloudFormation stack
and its nested stacks, :func:`state_targets` those of a Terraform state
(``terraform show -json``).

The knowledge base stack's own custom resource also stops running jobs, on its
Delete (``nested/bedrockkb/src/start_ingestion_job_custom_resource/handler.py``),
without depending on this package, so a change to how jobs are stopped belongs there
too. The integration-test harness calls :func:`quiesce_stack` before its stack
deletes (``cancel_bedrock_ingestion_jobs`` in ``scripts/sdlc/codebuild_deployment.py``).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: How long to wait for stopped jobs to finish. Stopping a job takes seconds to a few
#: minutes; this bounds a delete that would otherwise hang.
DEFAULT_WAIT_SECONDS = 900
POLL_SECONDS = 10

#: The Scheduler universal target that starts an ingestion job.
INGESTION_TARGET_SUFFIX = ":bedrockagent:startIngestionJob"
NON_TERMINAL_STATUSES = ("STARTING", "IN_PROGRESS", "STOPPING")
#: Answers a later poll cannot change, so the data source is not waited for.
_DENIED = ("AccessDenied", "AccessDeniedException", "UnrecognizedClientException")
#: The fields of GetSchedule that UpdateSchedule takes back unchanged.
_SCHEDULE_FIELDS = (
    "Name",
    "GroupName",
    "ScheduleExpression",
    "ScheduleExpressionTimezone",
    "FlexibleTimeWindow",
    "Target",
    "Description",
    "StartDate",
    "EndDate",
    "KmsKeyArn",
    "ActionAfterCompletion",
)


@dataclass
class Targets:
    """``schedules`` as ``(group, name)``; ``data_sources`` as
    ``(knowledge base id, data source id)``."""

    schedules: List[Tuple[str, str]] = field(default_factory=list)
    data_sources: List[Tuple[str, str]] = field(default_factory=list)


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str(response.get("Error", {}).get("Code", ""))


def stack_targets(cfn: Any, stack_name: str, findings: List[str]) -> Targets:
    """The schedules and data sources of ``stack_name`` and its nested stacks.

    A stack whose resources cannot be listed is recorded in ``findings`` and skipped.
    A data source's physical id is ``<knowledge base id>|<data source id>``.
    """
    out = Targets()
    pending = [stack_name]
    paginator = cfn.get_paginator("list_stack_resources")
    while pending:
        stack = pending.pop(0)
        try:
            pages = list(paginator.paginate(StackName=stack))
        except Exception as exc:  # noqa: BLE001 - recorded per stack
            findings.append(f"knowledge base resources of {stack} not read: {exc}")
            continue
        for page in pages:
            for res in page.get("StackResourceSummaries", []):
                physical = res.get("PhysicalResourceId") or ""
                if not physical or "DELETE_COMPLETE" in str(
                    res.get("ResourceStatus", "")
                ):
                    continue
                kind = res.get("ResourceType")
                if kind == "AWS::CloudFormation::Stack":
                    pending.append(physical)
                elif kind == "AWS::Scheduler::Schedule":
                    # The template names no group, so the schedule is in "default".
                    out.schedules.append(("default", physical))
                elif kind == "AWS::Bedrock::DataSource" and "|" in physical:
                    kb, ds = physical.split("|", 1)
                    out.data_sources.append((kb, ds))
    return out


#: The state types of a schedule and a data source: the module's, and those of the
#: modules up to 0.6.18, which created both through the awscc provider (an
#: un-upgraded deployment is deleted from such a state).
SCHEDULE_TYPES = ("aws_scheduler_schedule", "awscc_scheduler_schedule")
DATA_SOURCE_TYPES = ("aws_bedrockagent_data_source", "awscc_bedrock_data_source")


def state_targets(resources: Iterable[Dict[str, Any]]) -> Targets:
    """The ingestion schedules and data sources among the resources of a
    ``terraform show -json`` state (``terraform_deploy._state_resources``)."""
    out = Targets()
    for res in resources:
        if res.get("mode", "managed") != "managed":
            continue
        vals = res.get("values") or {}
        kind = res.get("type")
        if kind in SCHEDULE_TYPES:
            target = vals.get("target")
            target = target[0] if isinstance(target, list) and target else target
            arn = str((target or {}).get("arn") or "")
            if arn.endswith(INGESTION_TARGET_SUFFIX) and vals.get("name"):
                out.schedules.append(
                    (str(vals.get("group_name") or "default"), str(vals["name"]))
                )
        elif kind in DATA_SOURCE_TYPES:
            kb, ds = vals.get("knowledge_base_id"), vals.get("data_source_id")
            if kb and ds:
                out.data_sources.append((str(kb), str(ds)))
    return out


def disable_schedules(scheduler: Any, schedules: List[Tuple[str, str]]) -> List[str]:
    """Disable each enabled schedule whose target starts an ingestion job.

    A schedule that is gone, already disabled, or has another target is left alone.
    Returns findings.
    """
    findings: List[str] = []
    for group, name in schedules:
        try:
            current = scheduler.get_schedule(Name=name, GroupName=group)
        except Exception as exc:  # noqa: BLE001 - reported per schedule
            if _error_code(exc) == "ResourceNotFoundException":
                continue
            findings.append(f"schedule {group}/{name} not read: {exc}")
            continue
        arn = str((current.get("Target") or {}).get("Arn") or "")
        if not arn.endswith(INGESTION_TARGET_SUFFIX):
            continue
        if current.get("State") == "DISABLED":
            continue
        update = {k: current[k] for k in _SCHEDULE_FIELDS if current.get(k)}
        try:
            scheduler.update_schedule(**update, State="DISABLED")
            logger.info(f"Disabled ingestion schedule {group}/{name}")
        except Exception as exc:  # noqa: BLE001 - reported per schedule
            findings.append(f"schedule {group}/{name} not disabled: {exc}")
    return findings


def _running(agent: Any, kb: str, ds: str) -> List[str]:
    jobs: List[str] = []
    paginator = agent.get_paginator("list_ingestion_jobs")
    for status in NON_TERMINAL_STATUSES:
        for page in paginator.paginate(
            knowledgeBaseId=kb,
            dataSourceId=ds,
            filters=[{"attribute": "STATUS", "operator": "EQ", "values": [status]}],
        ):
            jobs.extend(
                j["ingestionJobId"]
                for j in page.get("ingestionJobSummaries", [])
                if j.get("ingestionJobId")
            )
    return jobs


def stop_jobs(
    agent: Any,
    data_sources: List[Tuple[str, str]],
    *,
    wait_seconds: int = DEFAULT_WAIT_SECONDS,
    poll_seconds: int = POLL_SECONDS,
    sleep: Optional[Callable[[float], None]] = None,
    clock: Optional[Callable[[], float]] = None,
) -> List[str]:
    """Stop every running ingestion job on ``data_sources`` and wait until none runs.

    The data sources are listed again on every poll, so a job started during the wait
    is stopped too. A data source that is gone is done. Returns findings, among them
    one naming the jobs still running at the deadline.
    """
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    findings: List[str] = []
    deadline = clock() + wait_seconds
    waiting = list(dict.fromkeys(data_sources))
    asked: set = set()
    last: Dict[Tuple[str, str], List[str]] = {}
    unread: Dict[Tuple[str, str], str] = {}
    while waiting:
        still: List[Tuple[str, str, List[str]]] = []
        for kb, ds in waiting:
            try:
                jobs = _running(agent, kb, ds)
            except Exception as exc:  # noqa: BLE001 - polled again until the deadline
                if _error_code(exc) == "ResourceNotFoundException":
                    continue
                if _error_code(exc) in _DENIED:
                    # Waiting cannot change a refusal: report it and go on.
                    findings.append(f"ingestion jobs of {kb}/{ds} not read: {exc}")
                    continue
                # A read that fails (a throttle, most likely) says nothing about
                # the jobs, so the data source stays waited for; only the deadline
                # reports it, as glue_crawlers does for a crawler.
                unread[(kb, ds)] = str(exc)
                still.append((kb, ds, last.get((kb, ds), ["unread"])))
                continue
            unread.pop((kb, ds), None)
            last[(kb, ds)] = jobs
            if not jobs:
                continue
            for job in jobs:
                if job in asked:
                    continue
                asked.add(job)
                try:
                    agent.stop_ingestion_job(
                        knowledgeBaseId=kb, dataSourceId=ds, ingestionJobId=job
                    )
                    logger.info(f"Stopping ingestion job {job} of {kb}/{ds}")
                except Exception as exc:  # noqa: BLE001 - polled until the deadline
                    # Conflict: already stopping or finished. Anything else (a
                    # throttle) is asked again on the next poll.
                    if _error_code(exc) != "ConflictException":
                        asked.discard(job)
                    logger.info(f"Ingestion job {job} not stopped: {exc}")
            still.append((kb, ds, jobs))
        if not still:
            break
        if clock() >= deadline:
            findings.append(
                f"ingestion jobs still running after {wait_seconds}s: "
                + ", ".join(f"{kb}/{ds} ({', '.join(j)})" for kb, ds, j in still)
            )
            findings += [
                f"ingestion jobs of {kb}/{ds} not read: {err}"
                for (kb, ds), err in unread.items()
            ]
            break
        waiting = [(kb, ds) for kb, ds, _j in still]
        sleep(poll_seconds)
    return findings


def quiesce(
    scheduler: Any, agent: Any, targets: Targets, *, what: str = "delete", **wait: Any
) -> List[str]:
    """:func:`disable_schedules`, then :func:`stop_jobs`. Never raises.

    Every finding is logged as a warning saying the ``what`` is attempted anyway.
    """
    findings: List[str] = []
    try:
        findings += disable_schedules(scheduler, targets.schedules)
        findings += stop_jobs(agent, targets.data_sources, **wait)
    except Exception as exc:  # noqa: BLE001 - logged; the delete goes ahead
        findings.append(f"knowledge base ingestion not quiesced: {exc}")
    for finding in findings:
        logger.warning(f"{finding}; the {what} is attempted anyway")
    return findings


def quiesce_stack(
    cfn: Any, scheduler: Any, agent: Any, stack_name: str, **wait: Any
) -> List[str]:
    """:func:`stack_targets`, then :func:`quiesce`. Never raises."""
    unread: List[str] = []
    try:
        targets = stack_targets(cfn, stack_name, unread)
    except Exception as exc:  # noqa: BLE001 - logged; the delete goes ahead
        unread.append(f"knowledge base resources not read: {exc}")
        targets = Targets()
    for finding in unread:
        logger.warning(f"{finding}; the stack delete is attempted anyway")
    return unread + quiesce(scheduler, agent, targets, what="stack delete", **wait)
