# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Stop a stack's running Glue crawlers before the stack is deleted.

CloudFormation cannot delete an ``AWS::Glue::Crawler`` while it runs, and the
stack's ``DocumentSectionsCrawler`` runs on a daily schedule, so a stack delete
that overlaps a crawl fails. :func:`stop_stack_crawlers` finds every crawler in
the stack and its nested stacks, stops each one that is running, and waits a
bounded time for all of them to be ``READY``.

It never raises: anything it cannot do is logged and returned as a finding, and
the caller attempts the delete regardless, since a crawler that was not running
needs nothing and a delete that then fails names the crawler itself.

The integration-test harness has the same logic in
``scripts/sdlc/teardown_sweeps.py`` (``stop_crawlers``), which does not depend on
this package; fix both copies together.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, List, Optional

logger = logging.getLogger(__name__)

#: How long to wait for stopped crawlers to reach READY. A crawl stops within a
#: minute or two once asked; this bounds a delete that would otherwise hang.
DEFAULT_WAIT_SECONDS = 300
POLL_SECONDS = 10

#: StopCrawler answers these when there is nothing left to stop.
_NOTHING_TO_STOP = ("CrawlerNotRunningException", "CrawlerStoppingException")


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    return str(response.get("Error", {}).get("Code", ""))


def stack_crawlers(cfn: Any, stack_name: str) -> List[str]:
    """Names of the Glue crawlers in ``stack_name`` and its nested stacks."""
    crawlers: List[str] = []
    pending = [stack_name]
    paginator = cfn.get_paginator("list_stack_resources")
    while pending:
        stack = pending.pop(0)
        for page in paginator.paginate(StackName=stack):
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


def _state(glue: Any, name: str) -> Optional[str]:
    """READY, RUNNING or STOPPING; None when the crawler does not exist."""
    try:
        crawler = glue.get_crawler(Name=name).get("Crawler") or {}
    except Exception as exc:
        if _error_code(exc) == "EntityNotFoundException":
            return None
        raise
    return str(crawler.get("State") or "")


def stop_crawlers(
    glue: Any,
    crawlers: List[str],
    *,
    wait_seconds: int = DEFAULT_WAIT_SECONDS,
    poll_seconds: int = POLL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> List[str]:
    """Stop each running crawler and wait until all are READY. Never raises.

    Every crawler is asked to stop first and they are then waited on together.
    Returns findings (a state that could not be read, a refused stop, a crawler
    not READY by the deadline), each also logged as a warning.
    """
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
                    if _error_code(exc) not in _NOTHING_TO_STOP:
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
            except Exception as exc:  # noqa: BLE001 - reported per crawler
                findings.append(f"Glue crawler {name} state unreadable: {exc}")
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
        logger.warning(f"{finding}; the stack delete is attempted anyway")
    return findings


def stop_stack_crawlers(cfn: Any, glue: Any, stack_name: str, **wait: Any) -> List[str]:
    """:func:`stack_crawlers`, then :func:`stop_crawlers`. Never raises."""
    try:
        crawlers = stack_crawlers(cfn, stack_name)
    except Exception as exc:  # noqa: BLE001 - logged; the delete goes ahead
        finding = f"Glue crawlers not read, so none was stopped: {exc}"
        logger.warning(f"{finding}; the stack delete is attempted anyway")
        return [finding]
    return stop_crawlers(glue, crawlers, **wait)
