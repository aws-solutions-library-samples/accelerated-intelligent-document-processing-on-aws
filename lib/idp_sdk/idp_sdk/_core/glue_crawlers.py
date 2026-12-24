# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Stop a stack's running Glue crawlers before the stack is deleted.

CloudFormation cannot delete an ``AWS::Glue::Crawler`` while it runs, and the
stack's ``DocumentSectionsCrawler`` runs on a daily schedule, so a stack delete
that overlaps a crawl fails. :func:`stop_stack_crawlers` finds every crawler in
the stack and its nested stacks, stops each one that is running, and waits a
bounded time for all of them to be ``READY``.

A Terraform deployment has no stack to read: :func:`state_crawlers` reads the
crawler names from its state (``terraform show -json``), and ``idp-cli delete
--terraform`` passes them to :func:`stop_crawlers` before ``terraform destroy``,
which cannot delete a running crawler either.

It never raises: anything it cannot do is logged and returned as a finding, and
the caller attempts the delete regardless, since a crawler that was not running
needs nothing and a delete that then fails names the crawler itself.

The integration-test harness has the same logic, with the same bounds and the
same tolerated answers, in ``scripts/sdlc/teardown_sweeps.py`` (``stop_crawlers``,
#2742), which does not depend on this package; fix both copies together.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

#: How long to wait for stopped crawlers to reach READY. A crawler finishes its
#: current step before it stops, which takes minutes; this bounds a delete that
#: would otherwise hang.
DEFAULT_WAIT_SECONDS = 600
POLL_SECONDS = 15

#: StopCrawler answers these when there is nothing left to stop.
_NOTHING_TO_STOP = ("CrawlerNotRunningException", "CrawlerStoppingException")


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str(response.get("Error", {}).get("Code", ""))


def _is_code(exc: BaseException, codes: tuple) -> bool:
    """Whether ``exc`` carries one of ``codes``, as a botocore error code or, for an
    error that carries its code only in its message, in the message."""
    code = _error_code(exc)
    if code:
        return code in codes
    return any(c in str(exc) for c in codes)


def stack_crawlers(
    cfn: Any, stack_name: str, findings: Optional[List[str]] = None
) -> List[str]:
    """Names of the Glue crawlers in ``stack_name`` and its nested stacks.

    A stack whose resources cannot be listed is skipped and, when ``findings`` is
    given, recorded there, so the crawlers found in the other stacks are still
    returned; without ``findings`` the error propagates.
    """
    crawlers: List[str] = []
    pending = [stack_name]
    paginator = cfn.get_paginator("list_stack_resources")
    while pending:
        stack = pending.pop(0)
        try:
            pages = list(paginator.paginate(StackName=stack))
        except Exception as exc:  # noqa: BLE001 - recorded per stack when asked
            if findings is None:
                raise
            findings.append(f"Glue crawlers of {stack} not read: {exc}")
            continue
        for page in pages:
            for res in page.get("StackResourceSummaries", []):
                physical = res.get("PhysicalResourceId") or ""
                if not physical:
                    continue
                kind = res.get("ResourceType")
                if kind == "AWS::CloudFormation::Stack":
                    pending.append(physical)
                elif kind == "AWS::Glue::Crawler":
                    # A crawler's physical id is its name.
                    crawlers.append(physical)
    return sorted(set(crawlers))


#: The state types of a Glue crawler: the module's, and the awscc type of the
#: modules up to 0.6.18 (an un-upgraded deployment is deleted from such a state).
CRAWLER_TYPES = ("aws_glue_crawler", "awscc_glue_crawler")


def state_crawlers(resources: Iterable[Dict[str, Any]]) -> List[str]:
    """Names of the Glue crawlers among the resources of a ``terraform show -json``
    state (``terraform_deploy._state_resources``)."""
    names = {
        str((res.get("values") or {}).get("name"))
        for res in resources
        if res.get("mode", "managed") == "managed"
        and res.get("type") in CRAWLER_TYPES
        and (res.get("values") or {}).get("name")
    }
    return sorted(names)


def _state(glue: Any, name: str) -> Optional[str]:
    """READY, RUNNING or STOPPING; None when the crawler does not exist."""
    try:
        crawler = glue.get_crawler(Name=name).get("Crawler") or {}
    except Exception as exc:
        if _is_code(exc, ("EntityNotFoundException",)):
            return None
        raise
    # A crawler with no State reported is not one there is anything to wait for.
    return str(crawler.get("State") or "READY")


def stop_crawlers(
    glue: Any,
    crawlers: List[str],
    *,
    wait_seconds: int = DEFAULT_WAIT_SECONDS,
    poll_seconds: int = POLL_SECONDS,
    sleep: Optional[Callable[[float], None]] = None,
    clock: Optional[Callable[[], float]] = None,
    what: str = "stack delete",
) -> List[str]:
    """Stop each running crawler and wait until all are READY. Never raises.

    Every crawler is asked to stop first and they are then waited on together.
    Returns findings (a state that could not be read, a refused stop, a crawler
    not READY by the deadline), each also logged as a warning saying the ``what``
    is attempted anyway.
    """
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    findings: List[str] = []
    waiting: List[str] = []
    for name in crawlers:
        try:
            state = _state(glue, name)
            if state is None or state == "READY":
                continue
            if state == "RUNNING":
                try:
                    glue.stop_crawler(Name=name)
                    logger.info(f"Stopping running Glue crawler {name}")
                except Exception as exc:
                    if not _is_code(exc, _NOTHING_TO_STOP):
                        raise
            waiting.append(name)
        except Exception as exc:  # noqa: BLE001 - reported per crawler
            findings.append(f"Glue crawler {name} not stopped: {exc}")
    deadline = clock() + wait_seconds
    while waiting:
        pending = []
        for name in waiting:
            try:
                state = _state(glue, name)
            except Exception as exc:  # noqa: BLE001 - polled again until the deadline
                # A read that fails (a throttle, most likely) says nothing about
                # the crawler, so it stays waited for; only the deadline reports it.
                pending.append((name, f"state unreadable: {exc}"))
                continue
            if state not in (None, "READY"):
                pending.append((name, state))
        if not pending:
            break
        if clock() >= deadline:
            findings.append(
                f"Glue crawler(s) not READY after {wait_seconds}s: "
                + ", ".join(f"{n} ({s})" for n, s in pending)
            )
            break
        waiting = [n for n, _s in pending]
        sleep(poll_seconds)
    for finding in findings:
        logger.warning(f"{finding}; the {what} is attempted anyway")
    return findings


def stop_stack_crawlers(cfn: Any, glue: Any, stack_name: str, **wait: Any) -> List[str]:
    """:func:`stack_crawlers`, then :func:`stop_crawlers`. Never raises.

    A stack in the tree whose resources cannot be listed is reported and skipped;
    the crawlers of every other stack are still stopped.
    """
    unread: List[str] = []
    try:
        crawlers = stack_crawlers(cfn, stack_name, unread)
    except Exception as exc:  # noqa: BLE001 - logged; the delete goes ahead
        unread.append(f"Glue crawlers not read, so none was stopped: {exc}")
        crawlers = []
    for finding in unread:
        logger.warning(f"{finding}; the stack delete is attempted anyway")
    return unread + stop_crawlers(glue, crawlers, **wait)
