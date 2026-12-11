# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workflow metrics, in CloudWatch's embedded metric format (EMF).

The step function, the Workflow API function and the document signal function each
print one JSON line per metric to stdout. Lambda writes stdout to the function's own log
group, and CloudWatch Logs turns a line carrying an ``_aws`` block into the metric, so no
function needs ``cloudwatch:PutMetricData`` (an action with no resource-level scope).

The namespace is ``IDP/Workflows``. Every metric's one dimension set is fixed here
(``METRICS``) and starts with ``StackName``; the other dimensions are only the
definition-level names in ``DIMENSIONS``. Nothing else is ever written into a line:
``emit`` refuses a dimension the metric does not declare and a value that is not a
definition-level name, so no case id, claim or policy number, task id, document key or
fact value can reach a metric, a dimension or a property. The docs list every metric
(``docs/workflows-api.md``, "Metrics").

A calibration case (``calibration`` on its META) emits nothing: ``for_case`` returns a
recorder that drops every metric, so a calibration run never counts as production.

Emission never breaks processing. ``emit`` logs and swallows any failure, including one
of its own refusals.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)

NAMESPACE = "IDP/Workflows"
#: The dimension every dimension set starts with.
STACK_DIMENSION = "StackName"
#: The only other dimensions a workflow metric may carry. Each holds a definition-level
#: name, never a value from a case.
DIMENSIONS = ("WorkflowId", "Verdict", "TaskType", "StepKind", "ErrorCode")

COUNT = "Count"
SECONDS = "Seconds"
#: USD has no CloudWatch unit.
NONE = "None"

#: Metric name to (its dimensions after ``StackName``, its unit).
METRICS: dict[str, tuple[tuple[str, ...], str]] = {
    "CasesStarted": (("WorkflowId",), COUNT),
    "CasesClosed": (("WorkflowId", "Verdict"), COUNT),
    "StraightThrough": (("WorkflowId",), COUNT),
    "TasksCreated": (("WorkflowId", "TaskType"), COUNT),
    "TaskWaitSeconds": (("WorkflowId", "TaskType"), SECONDS),
    "TasksExpired": (("WorkflowId", "TaskType"), COUNT),
    "DefaultRefer": (("WorkflowId",), COUNT),
    "ReviewerOverride": (("WorkflowId", "TaskType"), COUNT),
    "StepErrors": (("WorkflowId", "StepKind", "ErrorCode"), COUNT),
    "StepTimeouts": (("WorkflowId", "StepKind"), COUNT),
    "DocumentWaitSeconds": (("WorkflowId",), SECONDS),
    "CaseCostUsd": (("WorkflowId",), NONE),
    # A document matched waiting steps of more than one case, so it belongs to no
    # workflow in particular (``correlation``).
    "WorkflowCorrelationAmbiguous": ((), COUNT),
    # A trigger's arrival did not start a case: its inputs or message body were
    # refused, or its revision cannot start one (``triggers``).
    "TriggerRefused": (("WorkflowId",), COUNT),
    # An object under the intake root, or a message from a mapped queue, that no live
    # trigger claims, so it starts nothing.
    "TriggerUnmatched": ((), COUNT),
}

#: Definition ids, task type ids and verdicts (``models.ID_PATTERN``).
_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
#: Step kinds as the compiler names them (``human_task``), plus ``execution``.
_KIND = re.compile(r"^[a-z][a-z_]{0,31}$")
#: Error names: Step Functions' (``States.Timeout``), Lambda's and exception class
#: names (``DocumentFailed``, ``Lambda.Unknown``). Never an error message.
_ERROR_CODE = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,127}$")
_PATTERNS = {
    "WorkflowId": _ID,
    "Verdict": _ID,
    "TaskType": _ID,
    "StepKind": _KIND,
    "ErrorCode": _ERROR_CODE,
}
#: A stack name (CloudFormation's own rule).
_STACK = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,127}$")


def error_code(code: Any) -> str:
    """An error name as the ``ErrorCode`` dimension: the name itself when it has the
    shape of one, else ``Unknown`` (so no free text reaches a dimension)."""
    text = code if isinstance(code, str) else ""
    return text if _ERROR_CODE.match(text) else "Unknown"


class MetricRefused(ValueError):
    """A metric, dimension or value this module does not emit."""


def record(
    name: str,
    value: float,
    stack_name: str,
    dimensions: Mapping[str, str],
    *,
    timestamp_ms: Optional[int] = None,
) -> dict[str, Any]:
    """The EMF document for one metric value. Raises ``MetricRefused`` for an unknown
    metric, a dimension the metric does not declare (or one it lacks), a dimension value
    that is not a definition-level name, or a value that is not a finite number."""
    if name not in METRICS:
        raise MetricRefused(f"{name!r} is not a workflow metric")
    declared, unit = METRICS[name]
    given = dict(dimensions)
    if set(given) != set(declared):
        raise MetricRefused(
            f"{name} takes the dimensions {', '.join(declared) or 'none'} "
            f"(besides StackName), not {', '.join(sorted(given)) or 'none'}"
        )
    if not _STACK.match(str(stack_name or "")):
        raise MetricRefused("the stack name is missing or malformed")
    for key in declared:
        text = given[key]
        if not isinstance(text, str) or not _PATTERNS[key].match(text):
            # The value is not repeated: a refused value may be the very thing this
            # check keeps out of the logs.
            raise MetricRefused(f"the {key} of {name} is not a definition-level name")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MetricRefused(f"the value of {name} is not a number")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise MetricRefused(f"the value of {name} is not finite")
    return {
        "_aws": {
            "Timestamp": int(
                timestamp_ms if timestamp_ms is not None else time.time() * 1000
            ),
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": [[STACK_DIMENSION, *declared]],
                    "Metrics": [{"Name": name, "Unit": unit}],
                }
            ],
        },
        STACK_DIMENSION: stack_name,
        **{key: given[key] for key in declared},
        name: int(value) if isinstance(value, int) else number,
    }


def _stdout(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


@dataclass
class WorkflowMetrics:
    """Emits workflow metrics for one stack. ``enabled`` False (the default, and what a
    missing stack name gives) drops every metric: unit tests and tools that build a
    runner without a stack emit nothing."""

    stack_name: str = ""
    enabled: bool = False
    #: Where each EMF line goes; stdout in a Lambda function.
    write: Callable[[str], None] = field(default=_stdout, repr=False)

    @classmethod
    def for_stack(cls, stack_name: str) -> "WorkflowMetrics":
        return cls(stack_name=stack_name, enabled=bool(stack_name))

    def emit(self, name: str, value: float, **dimensions: str) -> None:
        """Emit one value. Never raises: a failure is logged (without the value or the
        dimensions) and the metric is dropped."""
        if not self.enabled:
            return
        try:
            line = json.dumps(
                record(name, value, self.stack_name, dimensions),
                separators=(",", ":"),
            )
            self.write(line)
        except Exception:  # noqa: BLE001 - a metric must never fail the work it counts
            logger.warning("workflow metric %s was not emitted", name, exc_info=True)

    def for_case(self, case: Optional[Mapping[str, Any]]) -> "WorkflowMetrics":
        """This recorder, or one that drops everything for a calibration case."""
        if not self.enabled or is_calibration(case):
            return _DISABLED
        return self

    def case_metric(
        self,
        case: Optional[Mapping[str, Any]],
        name: str,
        value: float,
        **dimensions: str,
    ) -> None:
        """Emit for ``case``'s workflow (its ``WorkflowId``), unless it is a calibration
        case. Never raises."""
        recorder = self.for_case(case)
        if not recorder.enabled:
            return
        try:
            workflow_id = str(((case or {}).get("workflow") or {}).get("id") or "")
        except Exception:  # noqa: BLE001 - a malformed case drops the metric
            logger.warning("workflow metric %s: the case has no workflow", name)
            return
        recorder.emit(name, value, WorkflowId=workflow_id, **dimensions)


_DISABLED = WorkflowMetrics()


def is_calibration(case: Optional[Mapping[str, Any]]) -> bool:
    """Whether a case (as ``CaseStore.get_case`` returns it) belongs to a calibration run."""
    try:
        return bool((case or {}).get("calibration"))
    except Exception:  # noqa: BLE001 - unreadable: treat as calibration, emit nothing
        return True


def seconds_between(start: Any, end: Any) -> Optional[float]:
    """Seconds from one ISO-8601 time (``now_iso``'s format) to another; None when either
    is missing or unreadable, or the interval is negative."""

    def parse(text: Any) -> Optional[dt.datetime]:
        if not isinstance(text, str) or not text:
            return None
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)

    first, last = parse(start), parse(end)
    if first is None or last is None:
        return None
    seconds = (last - first).total_seconds()
    return seconds if seconds >= 0 else None


def is_straight_through(events: Iterable[Mapping[str, Any]]) -> bool:
    """A case no human task took part in: no ``task_created`` event in its history."""
    return not any(event.get("type") == "task_created" for event in events)


# ---------------------------------------------------------------------------
# Cost
# ---------------------------------------------------------------------------

#: Events that carry the Bedrock metering of a model call the runtime made: an agent
#: step's output, and the error an agent step records when its answer never matched
#: its schema.
_METERED_EVENTS = ("agent_output", "error")


def case_metering(events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The Bedrock metering of every model call the runtime made for a case, merged
    (``<context>/bedrock/<model>`` to its token counts)."""
    from ..utils.metering import merge_metering_data

    total: dict[str, Any] = {}
    for event in events:
        if event.get("type") not in _METERED_EVENTS:
            continue
        metering = (event.get("output") or {}).get("metering")
        if isinstance(metering, Mapping) and metering:
            total = merge_metering_data(total, dict(metering))
    return total


def case_cost_usd(
    events: Iterable[Mapping[str, Any]],
    pricing_map: Optional[Mapping[str, Mapping[str, float]]],
) -> Optional[float]:
    """The case's runtime Bedrock cost in USD, priced with the host's pricing rules
    (``reporting.pricing``). ``0.0`` for a case that made no model call. None when it
    made calls none of which could be priced (no pricing, or no entry for the model): a
    pricing gap is never reported as $0. A partly priced case gives the priced part, and
    the unpriced rows are logged."""
    metering = case_metering(events)
    if not metering:
        return 0.0
    if not pricing_map:
        logger.warning("workflow case cost: no pricing is available; not emitted")
        return None
    from ..reporting.pricing import estimate_metering_cost

    cost = estimate_metering_cost(metering, pricing_map)
    if cost.unpriced_row_count:
        logger.warning(
            "workflow case cost: %d metering rows have no price (%s); the cost "
            "leaves them out",
            cost.unpriced_row_count,
            ", ".join(sorted(cost.unpriced_rows)),
        )
    return cost.estimated_cost_usd


@dataclass
class PricingCache:
    """The stack's merged pricing (``ConfigurationManager.get_merged_pricing``) as a
    ``reporting.pricing`` map, read at most every ``ttl_seconds`` in one execution
    environment. Any read failure gives None, so the cost is not emitted."""

    table_name: str
    #: The configuration table's Region: the function's own (``AWS_REGION``).
    region: Optional[str] = None
    ttl_seconds: float = 300.0
    clock: Callable[[], float] = field(default=time.monotonic, repr=False)
    _map: Optional[dict[str, dict[str, float]]] = field(default=None, repr=False)
    _read_at: Optional[float] = field(default=None, repr=False)

    def __call__(self) -> Optional[dict[str, dict[str, float]]]:
        now = self.clock()
        if self._read_at is not None and now - self._read_at < self.ttl_seconds:
            return self._map
        self._read_at = now
        try:
            from ..config.configuration_manager import ConfigurationManager
            from ..reporting.pricing import build_pricing_map

            pricing = ConfigurationManager(
                table_name=self.table_name, region=self.region
            ).get_merged_pricing()
            self._map = build_pricing_map(pricing.pricing) if pricing else None
        except Exception:  # noqa: BLE001 - cost is best effort
            logger.warning(
                "workflow case cost: pricing could not be read", exc_info=True
            )
            self._map = None
        return self._map
