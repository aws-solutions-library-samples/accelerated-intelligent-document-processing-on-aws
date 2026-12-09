# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the workflows step function does for each Lambda-backed state (SPEC section 5.1).

A compiled state machine invokes one function for every ``decision``, ``lookup``,
``accumulate`` and ``verdict`` step, for the built-in ``refer`` and ``info_not_found``
verdicts, and to record an error before a refer. ``StepRunner.run`` takes the event the
compiler builds (``caseId``, ``stepId``, ``kind``, ``step``, ``args``, ``context``, and
``exportKeys`` inside a fork branch) and answers ``{"status", "output", …}``, where status
is ``ok``, ``refer``, ``info_not_found`` or ``not_found``. The state machine routes on it.

Every step's result is written to the case store before the function returns. Exports are
evaluated in Step Functions, so before each step the function compares the context it was
given with the fold of the case's events and records a ``context_exported`` event for each
top-level key that differs; replaying the case store therefore gives the execution's
context at every step. Inside a fork branch it compares only the keys that branch writes,
because a sibling branch's writes are in the case store but not in this branch's context.

Amounts are decimal text in every output (``"486"``, ``"100.00"``): JSONata numbers are
binary floats, so a definition moves amounts and never computes them; arithmetic belongs
to DMN. A step that receives a binary float with a fraction where an amount belongs refers
the case rather than round it.

A calibration case (``calibration`` on its META, started by a calibration run) is run
the same way with these differences (``calibration``): its policy lookups and running
totals read the case's fixture through a sandboxed policy store, never the policies
table; its human tasks and ``wait_document`` steps are answered at once from the case's
script, and a step the script does not answer fails the case; its record lookups read
the script's records, never the InputBucket, and find none the script does not give;
the rule set its policy or a record names may be a draft; and its verdict, or its failed
execution, records the case's result in its run.

Each step emits the workflow metrics of what it did (``metrics``): a case closed (and
whether a person took part, and what the runtime's model calls cost), a task created or
expired, a step that failed, timed out or referred with no target the definition names,
and an answer the task type's ``override`` condition counts. A calibration case emits
none, and a metric that cannot be emitted never fails the step.

Nothing here logs a value from a case: only the step id, the kind and the outcome.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from .cases import CaseStore, case_title, fold, now_iso
from .decision import combine_items, evaluate_decision_step
from .definitions import DefinitionNotFound, DefinitionStore
from .metrics import (
    WorkflowMetrics,
    case_cost_usd,
    case_metering,
    error_code,
    is_straight_through,
)
from .models import RESERVED_CONTEXT_KEYS, RULESET_REF, RuleSet, term_value_error
from .policies import (
    AccumulatorConflict,
    PolicyError,
    PolicyNotFound,
    PolicyStore,
    entry_key,
    period_start,
)
from .tasks import (
    TaskStore,
    _iso_after,
    live_tasks,
    task_id,
    waiting_on_task,
)

logger = logging.getLogger(__name__)

SYSTEM = {"kind": "system", "id": "workflow-runtime"}
_DECIMAL_TEXT = re.compile(r"^-?\d+(\.\d+)?$")
_DECIMAL_TERMS = ("money", "percent", "number")
_MISSING = object()
#: Kinds whose result the state machine routes on, so a ``refer`` result goes to the
#: step's ``onRefer`` or ``onError``, or by default to the refer.
_ROUTED_KINDS = frozenset(
    {
        "decision",
        "lookup",
        "accumulate",
        "run_profile",
        "wait_document",
        "action",
        "agent",
    }
)
#: The ``error`` event a refused document or wait records, by kind.
_REFUSAL_CODES = {"run_profile": "DocumentRefused", "wait_document": "WaitRefused"}
#: Error names that mean a step's time passed (``StepTimeouts``, not ``StepErrors``).
TIMEOUT_CODES = frozenset({"States.Timeout", "DocumentTimedOut"})


class VerdictRefused(Exception):
    """A verdict step could not write its verdict as given. Raised, not returned: a
    verdict task goes straight to the end, so the state machine's Catch must see it."""


class TaskRefused(Exception):
    """A human task could not be created. Raised, not returned: a ``.waitForTaskToken``
    state ignores what the function returns, so only a failed invoke reaches its Catch
    (the error is recorded and the case refers)."""


class StepRefusal(Exception):
    """The step cannot do its work as given: the case refers (or ends in
    ``info_not_found`` when ``missing`` names what was absent)."""

    def __init__(
        self, reason: str, *, missing: Optional[list[dict[str, str]]] = None
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.missing = missing or []

    def result(self) -> dict[str, Any]:
        status = "info_not_found" if self.missing else "refer"
        return {
            "status": status,
            "output": {},
            "reason": self.reason,
            "missing": self.missing,
        }


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


def decimal_text(value: Decimal) -> str:
    return format(value, "f")


def wire(value: Any) -> Any:
    """A value as the step returns it: every Decimal as decimal text."""
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, Mapping):
        return {k: wire(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [wire(v) for v in value]
    return value


def plain(value: Any) -> Any:
    """A stored record as JSON: integral Decimals as int, others as decimal text."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else decimal_text(value)
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def storable(value: Any) -> Any:
    """A context value as the case store accepts it: a binary float becomes the Decimal
    of its shortest representation (the store refuses floats)."""
    if isinstance(value, float):
        return (
            Decimal(repr(value))
            if value == value and abs(value) != float("inf")
            else str(value)
        )
    if isinstance(value, Mapping):
        return {k: storable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [storable(v) for v in value]
    return value


def _comparable(value: Any) -> Any:
    value = storable(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, Decimal)):
        return Decimal(value)
    if isinstance(value, Mapping):
        return {k: _comparable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_comparable(v) for v in value]
    return value


def amount(value: Any, name: str) -> Decimal:
    """An amount from a step's arguments: decimal text, an int, or a Decimal. A float with
    a fraction, or anything else, is refused."""
    if isinstance(value, bool):
        raise StepRefusal(f"{name} is not an amount")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if value == value and value.is_integer():
            return Decimal(int(value))
        raise StepRefusal(
            f"{name} is a binary floating-point number; compute amounts in a DMN decision "
            "and pass its decimal text"
        )
    if isinstance(value, str) and _DECIMAL_TEXT.match(value.strip()):
        return Decimal(value.strip())
    raise StepRefusal(f"{name} is not a decimal amount")


def engine_values(value: Any, path: str = "inputs") -> Any:
    """A decision context as the engine takes it: decimal text becomes a Decimal (as in
    ``evaluateDecision``); an integral float an int; a float with a fraction refers."""
    if isinstance(value, float):
        return amount(value, path)
    if isinstance(value, str) and _DECIMAL_TEXT.match(value):
        try:
            return Decimal(value)
        except InvalidOperation:  # pragma: no cover - the pattern admits only decimals
            return value
    if isinstance(value, Mapping):
        return {k: engine_values(v, f"{path}.{k}") for k, v in value.items()}
    if isinstance(value, list):
        return [engine_values(v, f"{path}[{i}]") for i, v in enumerate(value)]
    return value


def _a_value(type_: str) -> str:
    """``a money value``, ``an integer value``."""
    return f"{'an' if type_[:1] in 'aeiou' else 'a'} {type_} value"


def _at_path(record: Mapping[str, Any], path: str) -> Any:
    """The value at a dotted path through a record's objects, or None."""
    node: Any = record
    for part in path.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node


def resolved_parameters(
    rule_set: RuleSet,
    record: Mapping[str, Any],
    names: Optional[Collection[str]] = None,
    *,
    record_name: str = "the policy record",
) -> dict[str, dict[str, Any]]:
    """Each parameter's value for this record (a policy, or the record a record lookup
    read), with where it came from: ``{name: {value, source, field?, usedDefault?}}``.
    Decimal values are decimal text.

    A ``document`` or ``owner`` term has its own value. A ``lookup`` term reads its
    ``field`` from the record and falls back to its value (``usedDefault``); with
    neither, the step refers, naming the parameter. A term in ``declarationsOverride``
    is a lookup of ``declarations.<name>``: the declaration replaces its value when the
    record has one. A ``computed`` term is left to the DMN, so it is not here. ``names``
    limits the result to those terms. A refusal's reason names the parameter and the
    field (calling the record ``record_name``), never a value."""
    declarations = record.get("declarations") or {}
    out: dict[str, dict[str, Any]] = {}
    for name, term in rule_set.terms.items():
        if (names is not None and name not in names) or term.source == "computed":
            continue
        label = term.label or name
        value = term.value
        entry: dict[str, Any] = {"source": term.source}
        if name in rule_set.declarations_override:
            entry = {"source": "lookup", "field": f"declarations.{name}"}
            if name in declarations:
                value = declarations[name]
            elif value is None:
                raise StepRefusal(
                    f"parameter {label!r} has no value: {record_name} has no "
                    f"declarations.{name}, and the rule set gives no default"
                )
            else:
                entry["usedDefault"] = True
        elif term.source == "lookup":
            field_path = term.lookup.field if term.lookup is not None else ""
            entry["field"] = field_path
            found = _at_path(record, field_path) if field_path else None
            if found is not None:
                found = plain(found)
                if term_value_error(term.type, found) is not None:
                    raise StepRefusal(
                        f"parameter {label!r}: {record_name}'s {field_path} is "
                        f"not {_a_value(term.type)}"
                    )
                value = found
            elif value is not None:
                entry["usedDefault"] = True
            else:
                raise StepRefusal(
                    f"parameter {label!r} has no value: {record_name} has no "
                    f"{field_path or 'field to look up'}, and the rule set gives no "
                    "default"
                )
        elif value is None:
            # A document or owner-set term with no value fails validation; one that
            # reached a case anyway refers rather than pass null to the rules.
            raise StepRefusal(f"parameter {label!r} has no value")
        if term.type in _DECIMAL_TERMS:
            value = decimal_text(amount(plain(value), f"term {name}"))
        entry["value"] = plain(value)
        out[name] = entry
    return out


def rule_set_parameters(
    rule_set: RuleSet, policy: Optional[Mapping[str, Any]] = None
) -> dict[str, dict[str, Any]]:
    """The parameters a rule set gives on its own, for a rule-set calibration case,
    which has no policy lookup: ``{name: {value, source, field?, usedDefault?}}``, as
    ``resolved_parameters`` writes them.

    ``document`` and ``owner`` terms take their value. A ``lookup`` term (or a term in
    ``declarationsOverride``) reads its field from ``policy``, the case's own policy
    when it carries one, as a real case reads the policy record, and falls back to its
    default; with neither it is left out, and so is a ``computed`` term. A value of the
    wrong type in ``policy`` refuses, naming the parameter and the field, never the
    value."""
    out: dict[str, dict[str, Any]] = {}
    for name, term in rule_set.terms.items():
        if term.source == "computed":
            continue
        value = term.value
        entry: dict[str, Any] = {"source": term.source}
        if term.source == "lookup" or name in rule_set.declarations_override:
            field_path = (
                f"declarations.{name}"
                if name in rule_set.declarations_override
                else (term.lookup.field if term.lookup is not None else "")
            )
            entry = {"source": "lookup", "field": field_path}
            found = _at_path(policy, field_path) if policy and field_path else None
            if found is not None:
                found = plain(found)
                if term_value_error(term.type, found) is not None:
                    raise StepRefusal(
                        f"parameter {term.label or name!r}: the case's policy "
                        f"{field_path} is not {_a_value(term.type)}"
                    )
                value = found
            elif value is not None:
                entry["usedDefault"] = True
            else:
                continue
        elif value is None:
            continue
        if term.type in _DECIMAL_TERMS:
            value = decimal_text(amount(plain(value), f"term {name}"))
        entry["value"] = plain(value)
        out[name] = entry
    return out


def resolved_terms(
    rule_set: RuleSet,
    policy: Mapping[str, Any],
    names: Optional[Collection[str]] = None,
) -> dict[str, Any]:
    """Each parameter's value for this policy, ``{name: value}``, as
    ``resolved_parameters`` resolves it: what ``$context.policy.terms`` holds."""
    return {
        name: entry["value"]
        for name, entry in resolved_parameters(rule_set, policy, names).items()
    }


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------


@dataclass
class StepRunner:
    cases: CaseStore
    definitions: DefinitionStore
    policies: Optional[PolicyStore] = None
    #: A ``KieEngine`` (or anything with its ``evaluate_model``).
    engine: Any = None
    #: A ``documents.DocumentSubmitter``, for ``run_profile`` steps; None on a stack
    #: that cannot submit documents.
    documents: Any = None
    #: A ``correlation.WaitRegistrar``, for ``wait_document`` steps; None on a stack
    #: that cannot correlate documents.
    waits: Any = None
    #: An ``actions.ActionSender``, for ``action`` steps; None where the stack sends
    #: nothing.
    actions: Any = None
    #: An ``agent_steps.AgentCaller``, for ``agent`` steps; None without a model.
    agents: Any = None
    #: A ``documents.TaskTokens``: a calibration case's human task or awaited document
    #: resolves its own task token with the scripted answer.
    callbacks: Any = None
    #: The host's review queues (``review_queues.service.create_case_item_service``),
    #: where a human task step puts its review item; None on a stack without them.
    review_items: Any = None
    #: The workflow metrics (``metrics.WorkflowMetrics``); disabled unless given.
    metrics: WorkflowMetrics = field(default_factory=WorkflowMetrics)
    #: The stack's pricing map for ``CaseCostUsd`` (``metrics.PricingCache``), or None.
    pricing: Optional[Callable[[], Optional[Mapping[str, Any]]]] = None
    #: A boto3 ``s3`` client and the InputBucket, for ``record`` lookups; None and
    #: empty on a stack that cannot read records.
    s3: Any = None
    input_bucket: str = ""
    _revisions: dict[tuple[str, str, int], dict[str, Any]] = field(
        default_factory=dict, repr=False
    )
    #: The script of the calibration case the current step belongs to (``run``).
    _script: Optional[dict[str, Any]] = field(default=None, repr=False)

    def run(self, event: Mapping[str, Any]) -> dict[str, Any]:
        case_id = str(event["caseId"])
        step_id = str(event.get("stepId") or "")
        kind = str(event.get("kind") or "")
        step = dict(event.get("step") or {})
        args = event.get("args")
        context = event.get("context") or {}
        if kind == "task_override":
            return self._task_override(case_id, step_id, step, args)
        handler = _KINDS.get(kind)
        if handler is None:
            raise ValueError(f"unknown step kind {kind!r}")
        # Revisions are read once per step, never across invocations: a revision's
        # status can change (approved, then retired) between two steps.
        self._revisions = {}
        case = self.cases.get_case(case_id)
        #: The script of a calibration case, or None for every other case.
        self._script = self._calibration_script(case)
        events = self.cases.events(case_id)
        terminal = kind in ("refer", "info_not_found", "error")
        #: The task token of a ``.waitForTaskToken`` state (a human task).
        self._task_token = str(event.get("taskToken") or "")
        #: When the state machine entered this step's state (an accumulate step's
        #: visit); empty from a state machine compiled before it was passed.
        self._entered_time = str(event.get("enteredTime") or "")
        #: The agent steps whose output the context holds (``agentOutputs``).
        self._agent_outputs = (
            context.get("agentOutputs") if isinstance(context, Mapping) else None
        )
        try:
            self._record_exports(
                case_id,
                step_id,
                events,
                context,
                event.get("exportKeys"),
                previous=str(event.get("previousStepId") or ""),
            )
        except Exception:  # noqa: BLE001 - a terminal records its verdict regardless
            if not terminal:
                raise
            logger.error(
                "workflow step %s (%s): exports not recorded",
                step_id,
                kind,
                exc_info=True,
            )
        # One item of a decision with forEach is not a step of its own.
        if kind not in (
            "error",
            "refer",
            "info_not_found",
            "task_timeout",
            "decision_item",
        ):
            self.cases.append_event(
                case_id,
                "step_started",
                actor=SYSTEM,
                step_id=step_id,
                title=str(step.get("title") or ""),
                output={"kind": kind},
            )
        if kind in ("run_profile", "wait_document") and self._script is None:
            # Kept with the waiting document, so the document signal function can say
            # whether a refer its result causes is one the definition routes.
            step["referDefault"] = self._refers_by_default(case, step_id, "refer")
        try:
            result = handler(self, case, step_id, step, args)
        except StepRefusal as refusal:
            if kind in ("verdict", "refer", "info_not_found"):
                raise VerdictRefused(refusal.reason) from refusal
            result = refusal.result()
            if kind == "decision":
                # decision_evaluated carries the refusal's reason.
                self._record_decision(case_id, step_id, step, {}, {}, result)
            else:
                # The case routes on to refer (or info_not_found); without this event
                # its history would show the step starting and the case referring, and
                # not why.
                self._record_refusal(case, step_id, kind, step, refusal)
        if result.get("status") == "refer" and kind in _ROUTED_KINDS:
            self._count_refer(case, step_id, kind)
        logger.info(
            "workflow step %s (%s): %s", step_id or kind, kind, result["status"]
        )
        return result

    # --- metrics -------------------------------------------------------------------

    def _definition(self, case: Mapping[str, Any]) -> Any:
        from .models import WorkflowDefinition

        workflow = case["workflow"]
        rev = self._revision("workflow", workflow["id"], int(workflow["revision"]))
        return WorkflowDefinition.model_validate(rev["definition"])

    def _refers_by_default(
        self, case: Mapping[str, Any], step_id: str, path: str
    ) -> bool:
        """Whether ``step_id`` reaches a refer its definition does not name
        (``compiler.refers_by_default``). False when that cannot be read."""
        from .compiler import refers_by_default

        try:
            return refers_by_default(self._definition(case), step_id, path)
        except Exception:  # noqa: BLE001 - a metric question must not fail the step
            logger.warning(
                "workflow step %s: could not tell whether it refers by default",
                step_id,
                exc_info=True,
            )
            return False

    def _count_refer(self, case: Mapping[str, Any], step_id: str, kind: str) -> None:
        """A routed step's result was ``refer``: a refused document or wait records
        an error, and a step that names no target refers by default."""
        if kind in _REFUSAL_CODES:
            self.metrics.case_metric(
                case,
                "StepErrors",
                1,
                StepKind=kind,
                ErrorCode=_REFUSAL_CODES[kind],
            )
        if self.metrics.for_case(case).enabled and self._refers_by_default(
            case, step_id, "refer"
        ):
            self.metrics.case_metric(case, "DefaultRefer", 1)

    def _count_ended(
        self, case: Mapping[str, Any], events: list[dict[str, Any]]
    ) -> None:
        """What the runtime's own model calls for the case cost (``CaseCostUsd``)."""
        if not self.metrics.for_case(case).enabled:
            return
        try:
            # Pricing is read only for a case that made a model call.
            pricing = (
                self.pricing()
                if self.pricing is not None and case_metering(events)
                else None
            )
            cost = case_cost_usd(events, pricing)
        except Exception:  # noqa: BLE001 - cost is best effort
            logger.warning("workflow case cost was not computed", exc_info=True)
            return
        if cost is not None:
            self.metrics.case_metric(case, "CaseCostUsd", cost)

    def _task_override(
        self, case_id: str, step_id: str, step: Mapping[str, Any], args: Any
    ) -> dict[str, Any]:
        """An answered task's ``override.when``, as the state machine evaluated it
        (``compiler._Compiler._override``). True counts ``ReviewerOverride``. Records
        nothing in the case and never fails: the state machine passes the task's result
        on whatever this returns."""
        task_type = str(step.get("taskType") or "")
        args = args if isinstance(args, Mapping) else {}
        try:
            if "error" in args:
                logger.warning(
                    "workflow step %s: the override condition of task type %s could "
                    "not be evaluated (%s); no override is counted",
                    step_id,
                    task_type,
                    error_code(args.get("error")),
                )
            elif args.get("override") is True:
                case = self.cases.get_case(case_id)
                self.metrics.case_metric(
                    case, "ReviewerOverride", 1, TaskType=task_type
                )
            elif args.get("override") is not False:
                logger.warning(
                    "workflow step %s: the override condition of task type %s is not "
                    "a boolean; no override is counted",
                    step_id,
                    task_type,
                )
        except Exception:  # noqa: BLE001 - the answer has already moved the case on
            logger.warning(
                "workflow step %s: the override was not counted", step_id, exc_info=True
            )
        return {"status": "ok", "output": {}}

    def _record_refusal(
        self,
        case: Mapping[str, Any],
        step_id: str,
        kind: str,
        step: Mapping[str, Any],
        refusal: StepRefusal,
    ) -> None:
        record_refusal(
            self.cases,
            self.metrics,
            case,
            step_id,
            kind,
            str(step.get("title") or ""),
            refusal.reason,
            code="InfoNotFound" if refusal.missing else "StepRefused",
        )

    # --- exports -------------------------------------------------------------------

    def _record_exports(
        self,
        case_id: str,
        step_id: str,
        events: list[dict[str, Any]],
        context: Mapping[str, Any],
        keys: Optional[list[str]],
        previous: str = "",
    ) -> None:
        """Record what the context gained since the case store last saw it. The
        export belongs to the step that finished before this one (``previous``, which
        the state machine passes as ``previousStepId``); ``recordedBy`` is this step.
        A state machine compiled before ``previousStepId`` existed passes none, and
        the event then names no step."""
        folded = fold(events)
        names = list(context) if keys is None else [k for k in keys if k in context]
        changed = {
            name: context[name]
            for name in names
            if name not in RESERVED_CONTEXT_KEYS
            and _comparable(context[name]) != _comparable(folded.get(name, _MISSING))
        }
        if changed:
            self.cases.append_event(
                case_id,
                "context_exported",
                actor=SYSTEM,
                step_id=previous,
                output={"values": storable(changed), "recordedBy": step_id},
            )

    # --- reads ----------------------------------------------------------------------

    def _revision(self, kind: str, item_id: str, revision: int) -> dict[str, Any]:
        key = (kind, item_id, int(revision))
        if key not in self._revisions:
            self._revisions[key] = self.definitions.get_revision(
                kind, item_id, int(revision)
            )
        return self._revisions[key]

    def _rule_set(self, case: Mapping[str, Any]) -> tuple[Optional[RuleSet], dict]:
        bound = case.get("ruleSet") or {}
        if not bound.get("id"):
            return None, {}
        rev = self._revision("ruleSet", bound["id"], int(bound["revision"]))
        return RuleSet.model_validate(rev["ruleSet"]), dict(bound)

    def _calibration_script(self, case: Mapping[str, Any]) -> Optional[dict]:
        if not case.get("calibration"):
            return None
        from .calibration import load_script

        script = load_script(self.cases.table, str(case["caseId"]))
        if script is None:
            # Never run a calibration case against the live services.
            raise RuntimeError("the calibration case has no script")
        return script

    def _policy_store(self) -> PolicyStore:
        script = getattr(self, "_script", None)
        if script is not None:
            from .calibration import SandboxPolicyStore

            return SandboxPolicyStore(
                self.cases.table,
                script["runId"],
                script.get("policy"),
                script.get("accumulatorsBefore"),
                script["expiresAt"],
                str(script["caseId"]),
            )
        if self.policies is None:
            raise StepRefusal("the policy service is not available on this stack")
        return self.policies

    def _script_error(self, message: str) -> Exception:
        from .calibration import CalibrationScriptError

        return CalibrationScriptError(message)

    def _resolve_token(self, token: str, result: Mapping[str, Any]) -> None:
        """Resolve a calibration step's own task token with its scripted result."""
        if self.callbacks is None:
            raise RuntimeError("this stack cannot resolve a calibration step's token")
        self.callbacks.succeed(token, result)

    def _policy(self, step_id: str, args: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        if not isinstance(args, Mapping):
            raise StepRefusal(f"the args of {step_id} did not evaluate to an object")
        number = args.get("policyNumber")
        if not isinstance(number, str) or not number.strip():
            raise StepRefusal(
                "the policy number is missing",
                missing=[{"item": "policyNumber", "required_by": step_id}],
            )
        return dict(args), self._policy_store().get_policy(number.strip())

    # --- kinds ----------------------------------------------------------------------

    def _decision(self, case, step_id, step, args, item=_MISSING) -> dict[str, Any]:
        if step.get("forEach") is True:
            return self._decision_list(case, step_id, step, args)
        model_ref = str(step.get("model") or "")
        match = RULESET_REF.match(model_ref)
        if match:
            rule_set, bound = self._rule_set(case)
            if rule_set is None:
                raise StepRefusal(
                    f"{step_id} reads the rule set's model {match.group(1)!r}, and the "
                    "case has no rule set: look up a policy or a record that names one "
                    "first"
                )
            models, model_name = dict(rule_set.dmn), match.group(1)
            if model_name not in models:
                raise StepRefusal(
                    f"rule set {bound['id']} revision {bound['revision']} has no model "
                    f"{model_name!r}"
                )
        else:
            workflow = case["workflow"]
            definition = self._revision(
                "workflow", workflow["id"], int(workflow["revision"])
            )
            models, model_name = (
                dict(definition["definition"].get("models") or {}),
                model_ref,
            )
            if model_name not in models:
                raise StepRefusal(f"the workflow has no model {model_name!r}")
        if not isinstance(args, Mapping):
            raise StepRefusal(f"the inputs of {step_id} did not evaluate to an object")
        inputs = engine_values(dict(args))
        outcome = evaluate_decision_step(
            models=models,
            inputs=inputs,
            required=list(step.get("required") or []),
            decisions=list(step.get("decisions") or []) or None,
            model_name=model_name,
            model_ref=model_ref,
            engine=self.engine,
        )
        outputs = wire(outcome.outputs)
        result = {
            "status": outcome.status,
            "output": outputs,
            "reason": outcome.reason,
            "missing": outcome.missing,
        }
        self._record_decision(
            case["caseId"], step_id, step, inputs, outcome.event, result, item=item
        )
        return result

    def _decision_item(self, case, step_id, step, args) -> dict[str, Any]:
        """One item of a decision with forEach (``compiler._Compiler._for_each``): the
        decision on that item's inputs, recorded with the item's position (``item``,
        from 0). An item that cannot be evaluated refers, as the step would."""
        args = args if isinstance(args, Mapping) else {}
        index = args.get("index")
        try:
            return self._decision(case, step_id, step, args.get("inputs"), item=index)
        except StepRefusal as refusal:
            result = refusal.result()
            self._record_decision(
                case["caseId"], step_id, step, {}, {}, result, item=index
            )
            return result

    def _decision_list(self, case, step_id, step, args) -> dict[str, Any]:
        """A decision with forEach, after its Map: ``args`` is each item's result, in
        order, which ``combine_items`` makes the step's. Its ``decision_evaluated``
        holds the list as ``outputs``; replay folds it, and skips the items' own."""
        if not isinstance(args, list):
            raise StepRefusal(f"the items of {step_id} did not arrive as a list")
        result = combine_items(args)
        self._record_decision(case["caseId"], step_id, step, {}, {}, result)
        return result

    def _record_decision(
        self, case_id, step_id, step, inputs, event, result, item=_MISSING
    ) -> None:
        from .agent_steps import agent_values_read

        names = list(step.get("decisions") or []) or list(step.get("required") or [])
        outputs = result["output"]
        if not names:
            # The decisions evaluated, in order (with forEach, any item's).
            for each in outputs if isinstance(outputs, list) else [outputs]:
                names.extend(name for name in each if name not in names)
        self.cases.append_event(
            case_id,
            "decision_evaluated",
            actor=SYSTEM,
            step_id=step_id,
            title=str(step.get("title") or ""),
            inputs_used=storable(inputs),
            output=storable(
                {
                    "model": step.get("model", ""),
                    **dict(event),
                    "outcome": result["status"],
                    "outputs": outputs,
                    "decisionNames": names,
                    "reason": result.get("reason", ""),
                    "missing": result.get("missing") or [],
                    **agent_values_read(step, getattr(self, "_agent_outputs", None)),
                    # One item of a decision with forEach, from 0 (``fold`` skips it).
                    **({} if item is _MISSING else {"item": item}),
                }
            ),
        )

    def _lookup(self, case, step_id, step, args) -> dict[str, Any]:
        service = step.get("service")
        if service == "policy":
            return self._lookup_policy(case, step_id, args)
        if service == "accumulator":
            return self._lookup_accumulators(case, step_id, args)
        if service == "record":
            return self._lookup_record(case, step_id, step, args)
        raise StepRefusal(f"lookup of {service!r} is not available in this release")

    def _not_found(
        self, case_id: str, step_id: str, service: str, **recorded: Any
    ) -> dict[str, Any]:
        """``service`` found nothing: ``lookup_result`` says so, with ``recorded``."""
        self.cases.append_event(
            case_id,
            "lookup_result",
            actor=SYSTEM,
            step_id=step_id,
            output={"service": service, "found": False, **recorded},
        )
        return {
            "status": "not_found",
            "output": {},
            "reason": f"the {service} was not found",
        }

    def _lookup_policy(self, case, step_id, args) -> dict[str, Any]:
        try:
            _, policy = self._policy(step_id, args)
        except PolicyNotFound:
            return self._not_found(case["caseId"], step_id, "policy")
        return self._bind_rule_set(case, step_id, "policy", policy)

    def _bind_rule_set(
        self,
        case: Mapping[str, Any],
        step_id: str,
        service: str,
        record: Mapping[str, Any],
        **recorded: Any,
    ) -> dict[str, Any]:
        """The ``ok`` result of a lookup whose record binds the case's rule set: a
        policy, or a record with a ``ruleSet`` member.

        ``ruleSet: {id, revision?}`` names the rule set and its revision, or else its
        live one; a null ``ruleSet`` or an empty id names none. The revision must be
        approved (a calibration case may test a draft); a case bound to another rule
        set refuses, and so does a ``ruleSet`` of another shape. ``lookup_result``
        records the binding and the parameters that applied, with ``recorded``. The
        output is the record with ``ruleSet`` resolved and the parameters' values at
        ``terms``."""
        case_id = case["caseId"]
        reference = record.get("ruleSet")
        revision = reference.get("revision") if isinstance(reference, Mapping) else None
        if reference is not None and (
            not isinstance(reference, Mapping)
            or not isinstance(reference.get("id"), str)
            or (revision and not str(revision).isdecimal())
        ):
            raise StepRefusal(f"the {service}'s ruleSet is not {{id, revision?}}")
        resolved: Optional[dict[str, Any]] = None
        parameters: dict[str, dict[str, Any]] = {}
        if reference and reference["id"]:
            rule_set_id = reference["id"]
            try:
                if not revision:
                    revision = self.definitions.get("ruleSet", rule_set_id)[
                        "liveRevision"
                    ]
                if not revision:
                    raise StepRefusal(
                        f"the {service}'s rule set {rule_set_id} has no approved "
                        "revision"
                    )
                rev = self._revision("ruleSet", rule_set_id, int(revision))
            except DefinitionNotFound as error:
                raise StepRefusal(
                    f"the {service}'s rule set {rule_set_id} does not exist"
                ) from error
            # A calibration run may test a draft rule set through its fixture policy
            # or a scripted record.
            allowed = (
                ("approved", "draft") if self._script is not None else ("approved",)
            )
            if rev["status"] not in allowed:
                raise StepRefusal(
                    f"the {service}'s rule set {rule_set_id} revision {revision} is "
                    f"{rev['status']}, not approved"
                )
            resolved = {"id": rule_set_id, "revision": int(revision)}
            parameters = resolved_parameters(
                RuleSet.model_validate(rev["ruleSet"]),
                record,
                record_name=(
                    "the policy record" if service == "policy" else f"the {service}"
                ),
            )
        bound = case.get("ruleSet") or {}
        if bound.get("id") and bound != resolved:
            raise StepRefusal(
                f"the case is bound to rule set {bound['id']} revision "
                f"{bound.get('revision')}, and this {service} names another"
            )
        # The parameters that applied, with where each came from, so the case record
        # shows what the rules were given. Case data: recorded, never logged.
        self.cases.append_event(
            case_id,
            "lookup_result",
            actor=SYSTEM,
            step_id=step_id,
            output={
                "service": service,
                "found": True,
                **recorded,
                "ruleSet": resolved,
                "parameters": storable(parameters),
            },
        )
        if resolved and not bound.get("id"):
            self.cases.update_meta(case_id, ruleSet=resolved)
        terms = {name: entry["value"] for name, entry in parameters.items()}
        output = {**plain(record), "ruleSet": resolved, "terms": terms}
        return {"status": "ok", "output": output}

    def _plans(self, case) -> tuple[Optional[RuleSet], dict[str, str]]:
        """Accumulator name to the term that holds its plan amount."""
        rule_set, _ = self._rule_set(case)
        if rule_set is None:
            return None, {}
        return rule_set, {name: d.term for name, d in rule_set.accumulators.items()}

    def _totals(
        self,
        rule_set: Optional[RuleSet],
        policy: Mapping[str, Any],
        terms_of: Mapping[str, str],
        used: Mapping[str, Any],
    ) -> dict[str, dict[str, str]]:
        terms = (
            resolved_terms(rule_set, policy, {terms_of[name] for name in used})
            if rule_set is not None
            else {}
        )
        out = {}
        for name, used_value in used.items():
            if terms_of[name] not in terms:
                raise StepRefusal(
                    f"accumulator {name!r} has no plan amount: its term "
                    f"{terms_of[name]!r} has no value when the policy is looked up"
                )
            plan = Decimal(terms[terms_of[name]])
            spent = Decimal(str(used_value))
            out[name] = {
                "plan": decimal_text(plan),
                "used": decimal_text(spent),
                "remaining": decimal_text(plan - spent),
            }
        return out

    def _lookup_accumulators(self, case, step_id, args) -> dict[str, Any]:
        case_id = case["caseId"]
        try:
            request, policy = self._policy(step_id, args)
        except PolicyNotFound:
            return self._not_found(case_id, step_id, "policy")
        on = request.get("on")
        if not isinstance(on, str) or not on:
            raise StepRefusal(
                "the date the totals are read on is missing",
                missing=[{"item": "on", "required_by": step_id}],
            )
        rule_set, terms_of = self._plans(case)
        try:
            read = self._policy_store().read(
                policy["policyNumber"], on, list(terms_of), case_id=case_id
            )
        except PolicyError as error:
            raise StepRefusal(f"the running totals cannot be read: {error}") from error
        accumulators = self._totals(rule_set, policy, terms_of, read["values"])
        self.cases.append_event(
            case_id,
            "lookup_result",
            actor=SYSTEM,
            step_id=step_id,
            output={
                "service": "accumulator",
                "found": True,
                "policyNumber": policy["policyNumber"],
                "on": on,
                "periodStart": read["periodStart"],
                "used": {k: v["used"] for k, v in accumulators.items()},
                # This case's own entries the totals already held, so a later
                # accumulate step can tell its earlier visits from the ones since.
                "caseEntries": {
                    name: sorted(read["entries"].get(name) or {}) for name in terms_of
                },
            },
        )
        return {
            "status": "ok",
            "output": {
                "periodStart": read["periodStart"],
                "accumulators": accumulators,
            },
        }

    def _lookup_record(self, case, step_id, step, args) -> dict[str, Any]:
        """Read ``<prefix><id>.json`` from the InputBucket. The output is the record, a
        JSON object of at most ``documents.MAX_OUTPUT_BYTES``, and ``lookup_result``
        names its key and version; a record that names a rule set binds it
        (``_record_found``). A missing file is not found; a file that is not a JSON
        object, or is too large, refers. Any other read fault is raised, so a
        throttled read is retried."""
        from botocore.exceptions import ClientError

        from ..s3_targets import assert_object_name
        from .documents import MAX_OUTPUT_BYTES, ObjectTooLarge, read_s3_json

        case_id = case["caseId"]
        if not isinstance(args, Mapping):
            raise StepRefusal(f"the args of {step_id} did not evaluate to an object")
        record_id = args.get("id")
        if not isinstance(record_id, str) or not record_id.strip():
            raise StepRefusal(
                "the record id is missing",
                missing=[{"item": "id", "required_by": step_id}],
            )
        record_id = record_id.strip()
        try:
            # One key segment, so case data cannot name another folder.
            assert_object_name(record_id, what="the record id")
        except ValueError as error:
            raise StepRefusal(str(error)) from error
        key = f"{step.get('prefix') or ''}{record_id}.json"
        if self._script is not None:
            return self._scripted_record(case, step_id, key)
        if self.s3 is None or not self.input_bucket:
            raise StepRefusal("this stack cannot read records")
        too_large = (
            f"the record of {step_id} is larger than a step result can hold "
            f"({MAX_OUTPUT_BYTES} bytes)"
        )
        try:
            record, version_id = read_s3_json(
                self.s3, self.input_bucket, key, max_bytes=MAX_OUTPUT_BYTES
            )
        except ObjectTooLarge as error:
            raise StepRefusal(too_large) from error
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "NoSuchKey":
                raise
            return self._not_found(case_id, step_id, "record", key=key)
        except ValueError as error:
            raise StepRefusal(f"the record of {step_id} is not JSON") from error
        if not isinstance(record, Mapping):
            raise StepRefusal(f"the record of {step_id} is not a JSON object")
        output = plain(record)
        try:
            size = len(json.dumps(output, allow_nan=False))
        except ValueError as error:  # NaN or Infinity, which JSON has no value for
            raise StepRefusal(f"the record of {step_id} is not JSON") from error
        if size > MAX_OUTPUT_BYTES:
            raise StepRefusal(too_large)
        return self._record_found(case, step_id, output, key=key, versionId=version_id)

    def _scripted_record(self, case, step_id: str, key: str) -> dict[str, Any]:
        """A calibration case's record lookup: the script's ``records.<stepId>``, read
        as a file's record is, and never the InputBucket. A step the script gives no
        record finds none, as a policy number the fixture lacks is not found."""
        scripted = ((self._script or {}).get("records") or {}).get(step_id)
        if scripted is None:
            return self._not_found(case["caseId"], step_id, "record", key=key)
        return self._record_found(
            case, step_id, plain(storable(scripted)), key=key, scripted=True
        )

    def _record_found(
        self,
        case: Mapping[str, Any],
        step_id: str,
        record: Mapping[str, Any],
        **recorded: Any,
    ) -> dict[str, Any]:
        """A record lookup found ``record``. A record with a ``ruleSet`` member binds
        the case's rule set as a policy does (``_bind_rule_set``). Any other record is
        the output as it is, and ``lookup_result`` records ``recorded``."""
        if "ruleSet" in record:
            return self._bind_rule_set(case, step_id, "record", record, **recorded)
        self.cases.append_event(
            case["caseId"],
            "lookup_result",
            actor=SYSTEM,
            step_id=step_id,
            output={"service": "record", "found": True, **recorded},
        )
        return {"status": "ok", "output": plain(record)}

    def _accumulate(self, case, step_id, step, args) -> dict[str, Any]:
        case_id = case["caseId"]
        if not isinstance(args, Mapping):
            raise StepRefusal(f"the deltas of {step_id} did not evaluate to an object")
        deltas = {
            str(name): amount(value, f"delta {name}") for name, value in args.items()
        }
        last = next(
            (
                e["output"]
                for e in reversed(self.cases.events(case_id))
                if e["type"] == "lookup_result"
                and e["output"].get("service") == "accumulator"
                and e["output"].get("found")
            ),
            None,
        )
        if last is None:
            raise StepRefusal(
                f"{step_id} has no running totals to apply to: no accumulator lookup "
                "ran before it"
            )
        rule_set, terms_of = self._plans(case)
        undeclared = sorted(
            n for n, d in deltas.items() if n not in terms_of and d != 0
        )
        if undeclared:
            raise StepRefusal(
                "the rule set declares no accumulator named " + ", ".join(undeclared)
            )
        declared = {n: d for n, d in deltas.items() if n in terms_of}
        writes = {n: d for n, d in declared.items() if d != 0}
        store = self._policy_store()
        number, on = str(last["policyNumber"]), str(last["on"])
        seen = last.get("used") or {}
        # The entries the lookup's totals already held. A lookup recorded before this
        # was kept has none, and then every entry of the case counts as since it.
        known = last.get("caseEntries")
        visit = visit_of(step_id, getattr(self, "_entered_time", ""))
        key = entry_key(case_id, visit)
        result: dict[str, Any] = {}
        for attempt in (1, 2):
            fresh = store.read(number, on, list(declared), case_id=case_id)
            if any(key in fresh["entries"][n] for n in writes):
                # A retried invoke of a visit that applied: report, write nothing.
                result = {"applied": False}
                break
            stale = sorted(
                name
                for name in writes
                if Decimal(fresh["values"][name])
                - _since_lookup(fresh["entries"][name], known, name)
                != Decimal(str(seen.get(name, "0")))
            )
            if stale:
                raise StepRefusal(
                    "the running totals changed after this case read them ("
                    + ", ".join(stale)
                    + "), so the deltas were computed from stale values"
                )
            try:
                result = store.apply(
                    number,
                    on,
                    case_id,
                    {n: decimal_text(d) for n, d in writes.items()},
                    expected_versions={n: fresh["versions"][n] for n in writes},
                    visit=visit,
                )
                break
            except AccumulatorConflict as error:
                if attempt == 2:
                    raise StepRefusal(
                        "the running totals changed concurrently twice; refer for a "
                        "person to apply them"
                    ) from error
        used = {
            n: (result.get("after") or {}).get(n, fresh["values"][n]) for n in declared
        }
        policy = store.get_policy(number)
        accumulators = self._totals(rule_set, policy, terms_of, used)
        period = result.get("periodStart") or period_start(policy["startDate"], on)
        self.cases.append_event(
            case_id,
            "accumulator_applied",
            actor=SYSTEM,
            step_id=step_id,
            title=str(step.get("title") or ""),
            output={
                "periodStart": period,
                "deltas": {n: decimal_text(d) for n, d in deltas.items()},
                "applied": bool(result.get("applied")),
                "after": accumulators,
                # Where the deltas went and under which entry: reverseCaseVerdict
                # reads them back from here.
                "policyNumber": number,
                "on": on,
                "entry": key,
            },
        )
        return {
            "status": "ok",
            "output": {
                "periodStart": period,
                "applied": bool(result.get("applied")),
                "accumulators": accumulators,
            },
        }

    def _run_profile(self, case, step_id, step, args) -> dict[str, Any]:
        """Submit the step's document and return; the task waits for its token, which
        the document signal function resolves (``documents``). A refusal is resolved
        here, at once, so it is never returned: the task ignores the invoke's result."""
        if self._script is not None:
            scripted = self._scripted_document(
                case, step_id, step, args, kind="run_profile"
            )
            if scripted is not None:
                return scripted
            entry = (self._script.get("documents") or {}).get(step_id)
            uri = entry.get("uri") if isinstance(entry, Mapping) else entry
            if isinstance(uri, str) and isinstance(args, Mapping):
                # The case's own document replaces the one the definition names.
                args = {**args, "document": uri}
        if self.documents is None:
            raise RuntimeError("this stack cannot run run_profile steps")
        schema = None
        output = step.get("output")
        if isinstance(output, Mapping):
            schema = output.get("schema")
            if schema is None and output.get("ref"):
                workflow = case["workflow"]
                definition = self._revision(
                    "workflow", workflow["id"], int(workflow["revision"])
                )["definition"]
                schema = (definition.get("schemas") or {}).get(output["ref"])
        if self._script is not None:
            return self.documents.submit(
                case,
                step_id,
                step,
                args,
                output_schema=schema,
                calibration=str(self._script["runId"]),
            )
        return self.documents.submit(case, step_id, step, args, output_schema=schema)

    def _close(
        self, case: Mapping[str, Any], step_id: str, verdict: dict[str, Any]
    ) -> dict[str, Any]:
        case_id = case["caseId"]
        events = self.cases.events(case_id)
        existing = fold(events)["verdict"]
        if existing:
            # A retried invoke: the case's calibration result may still be missing.
            self._finish_calibration(case)
            return {"status": "ok", "output": plain(existing)}
        workflow = case.get("workflow") or {}
        rule_set = case.get("ruleSet") or {}
        verdict.update(
            {
                "workflow": f"{workflow.get('id')}@{workflow.get('revision')}",
                "ruleSet": f"{rule_set['id']}@{rule_set['revision']}"
                if rule_set.get("id")
                else None,
                "case": case_id,
            }
        )
        verdict = storable(verdict)
        self.cases.append_event(
            case_id, "verdict", actor=SYSTEM, step_id=step_id, output=verdict
        )
        self.cases.set_status(
            case_id,
            "closed",
            closedAt=now_iso(),
            verdict={
                "verdict": verdict["verdict"],
                "label": verdict.get("label", ""),
                "amount": verdict.get("amount"),
                "missing": verdict.get("missing") or [],
            },
        )
        self._finish_calibration(case)
        self.metrics.case_metric(case, "CasesClosed", 1, Verdict=verdict["verdict"])
        if is_straight_through(events):
            self.metrics.case_metric(case, "StraightThrough", 1)
        self._count_ended(case, events)
        return {"status": "ok", "output": plain(verdict)}

    def _calibration_store(self) -> Any:
        from .calibration import CalibrationStore

        return CalibrationStore(self.definitions.table)

    def _finish_calibration(self, case: Mapping[str, Any]) -> None:
        """Record a calibration case's result in its run (once)."""
        calibration = case.get("calibration") or {}
        if not calibration.get("runId"):
            return
        self._calibration_store().finish_case(
            str(calibration["runId"]),
            str(calibration["name"]),
            self.cases.events(str(case["caseId"])),
        )

    def _verdict(self, case, step_id, step, args) -> dict[str, Any]:
        args = dict(args or {}) if isinstance(args, Mapping) else {}
        value = args.get("amount")
        money = None
        if value is not None:
            money = {
                "value": decimal_text(amount(value, "the verdict amount")),
                "currency": str(step.get("currency") or "USD"),
            }
        return self._close(
            case,
            step_id,
            {
                "verdict": str(step.get("verdict") or ""),
                "label": str(step.get("label") or ""),
                "amount": money,
                "reasons": _reasons(args.get("reasons")) + _routed(step, args),
                "missing": _verdict_missing(args.get("missing"), step_id),
            },
        )

    def _refer(self, case, step_id, step, args) -> dict[str, Any]:
        args = dict(args or {}) if isinstance(args, Mapping) else {}
        reason = str(args.get("reason") or "the case was referred")
        return self._close(
            case,
            step_id,
            {
                "verdict": "refer",
                "label": "Referred to a person",
                "amount": None,
                "reasons": [{"text": reason}],
                "missing": _missing(args.get("missing")),
            },
        )

    def _info_not_found(self, case, step_id, step, args) -> dict[str, Any]:
        args = dict(args or {}) if isinstance(args, Mapping) else {}
        reason = args.get("reason")
        return self._close(
            case,
            step_id,
            {
                "verdict": "info_not_found",
                "label": "Information not found",
                "amount": None,
                "reasons": [{"text": str(reason)}] if reason else [],
                "missing": _missing(args.get("missing")),
            },
        )

    # --- human tasks -------------------------------------------------------------

    def _tasks(self) -> TaskStore:
        return TaskStore(self.cases.table)

    def _waiting(self, item: Any, token: str) -> dict[str, Any]:
        """The step waits on its review item, under this invoke's token."""
        case = item.case
        self._tasks().put_token(case.case_id, case.step_id, case.seq, token)
        return {"status": "waiting", "output": {"taskId": case.correlation_id}}

    def _human_task(self, case, step_id, step, args) -> dict[str, Any]:
        """Put the step's review item in its queue and return; the execution waits for
        its token, which the item's result resumes (``documents.DocumentSignal``)."""
        from ..review_queues.exceptions import ReviewConflict, ReviewValidationError
        from ..review_queues.keys import case_item_key
        from ..review_queues.models import CaseSubject
        from ..review_queues.parts import content_parts
        from .models import HumanTaskStep, WorkflowDefinition, _walk

        case_id = case["caseId"]
        token = self._task_token
        if not token:
            raise TaskRefused(f"{step_id} was invoked without a task token")
        if self._script is not None:
            return self._scripted_task(case, step_id, step, token)
        if self.review_items is None:
            raise TaskRefused("this stack has no review queues for human tasks")
        live = self.review_items.live_case_item(case_id, step_id)
        if live is not None:
            # A retried invoke of the same state: its token is the live one now.
            return self._waiting(live, token)
        workflow = case["workflow"]
        rev = self._revision("workflow", workflow["id"], int(workflow["revision"]))
        definition = WorkflowDefinition.model_validate(rev["definition"])
        model = next(
            (s for s in _walk(definition.steps) if s.id == step_id),
            None,
        )
        if not isinstance(model, HumanTaskStep):
            raise TaskRefused(f"{step_id} is not a human_task step of the revision")
        task_type = definition.task_types.get(model.task_type)
        if task_type is None:
            raise TaskRefused(f"the revision has no task type {model.task_type!r}")
        try:
            parts, dropped = content_parts(args, task_type.content)
        except ReviewValidationError as error:
            raise TaskRefused(error.message) from error
        queue = model.queue or task_type.queue or f"wf-{workflow['id']}"
        # Read past the cache, which can seed the Default queue. Until a workflow
        # writes its queues' questions, the queue must already ask the task type's.
        asked = self.review_items.directory.queue_defs.read_current(queue)
        if (
            asked is None
            or not asked.enabled
            or not task_type.questionnaire.same_questions(asked.questionnaire)
        ):
            raise TaskRefused(
                f"review queue {queue} is missing, off, or does not ask task type "
                f"{model.task_type}'s questions"
            )
        step_title = (model.title or task_type.title)[:200]
        now = now_iso()
        times = {
            "dueAt": _iso_after(now, task_type.sla_seconds)
            if task_type.sla_seconds
            else None,
            "expiresAt": _iso_after(now, model.timeout_seconds),
        }
        created = self.cases.append_event(
            case_id,
            "task_created",
            actor=SYSTEM,
            step_id=step_id,
            title=step_title,
            output={
                "taskType": model.task_type,
                "queue": asked.id,
                "questionnaire": {
                    "id": asked.questionnaire.id,
                    "version": asked.questionnaire.version,
                },
                "contentTypes": [part["type"] for part in parts],
                "droppedParts": dropped,
                "itemKey": case_item_key(case_id, step_id),
                **times,
            },
        )
        seq = int(created["seq"])
        subject = CaseSubject(
            case_id=case_id,
            workflow_id=workflow["id"],
            workflow_name=definition.name[:200] or None,
            workflow_revision=int(workflow["revision"]),
            step_id=step_id,
            step_title=step_title,
            seq=seq,
            correlation_id=task_id(case_id, step_id, seq),
            title=case_title(case)[:200],
            reason=_reason(parts),
            due_at=times["dueAt"],
            timeout_at=times["expiresAt"],
            test=bool(case.get("test")),
        )
        try:
            self.review_items.create_case_item(
                subject,
                queue=asked.id,
                questionnaire_version=asked.questionnaire.version,
                content=parts,
            )
        except ReviewConflict:
            # A concurrent attempt created it first: hand it this attempt's token.
            live = self.review_items.live_case_item(case_id, step_id)
            if live is None:
                raise
            return self._waiting(live, token)
        except ReviewValidationError as error:
            raise TaskRefused(error.message) from error
        self._tasks().put_token(case_id, step_id, seq, token)
        self.cases.set_status(
            case_id,
            "waiting",
            waitingOn=waiting_on_task({"stepId": step_id, "createdAt": now, **times}),
        )
        self.metrics.case_metric(case, "TasksCreated", 1, TaskType=model.task_type)
        return {"status": "waiting", "output": {"taskId": subject.correlation_id}}

    def _scripted_task(self, case, step_id, step, token) -> dict[str, Any]:
        """A calibration case's human task: no task is created; the script's answers,
        checked against the questionnaire as a person's would be, resume the execution
        at once. A step the script does not answer fails the case."""
        from ..review_queues.exceptions import ReviewValidationError
        from ..review_queues.questionnaire import Questionnaire, check_answers
        from .calibration import CALIBRATION_ACTOR_KIND, scripted_answers
        from .models import HumanTaskStep, WorkflowDefinition, _walk

        workflow = case["workflow"]
        rev = self._revision("workflow", workflow["id"], int(workflow["revision"]))
        definition = WorkflowDefinition.model_validate(rev["definition"])
        model = next((s for s in _walk(definition.steps) if s.id == step_id), None)
        if not isinstance(model, HumanTaskStep):
            raise TaskRefused(f"{step_id} is not a human_task step of the revision")
        task_type = definition.task_types.get(model.task_type)
        if task_type is None:
            raise TaskRefused(f"the revision has no task type {model.task_type!r}")
        script = scripted_answers(self._script or {}, step_id)
        if script is None:
            raise self._script_error(
                f"the calibration case has no scripted answer for human task {step_id}"
            )
        answers, drafts = script
        questionnaire = Questionnaire(
            id=f"{workflow['id']}.{model.task_type}",
            version=int(workflow["revision"]),
            questions=list(task_type.questionnaire.questions),
        )
        try:
            answers = check_answers(questionnaire, answers, mode="submit")
        except ReviewValidationError as error:
            raise self._script_error(
                f"the scripted answer for human task {step_id} does not fit its "
                f"questionnaire: {error}"
            ) from error
        actor = {
            "kind": CALIBRATION_ACTOR_KIND,
            "id": str((self._script or {}).get("runId") or ""),
        }
        answered_at = now_iso()
        output = {
            "answers": answers,
            "answeredBy": actor,
            "answeredAt": answered_at,
            "questionnaireVersion": questionnaire.version,
            "drafts": drafts,
        }
        self.cases.append_event(
            case["caseId"],
            "task_answered",
            actor=actor,
            step_id=step_id,
            title=model.title or task_type.title,
            output=storable(
                {
                    "taskId": None,
                    "answers": answers,
                    "answeredBy": actor,
                    "answeredAt": answered_at,
                    "questionnaire": {
                        "id": questionnaire.id,
                        "version": questionnaire.version,
                    },
                    "drafts": drafts,
                    "scripted": True,
                }
            ),
        )
        self._resolve_token(token, {"status": "ok", "output": output})
        return {"status": "ok", "output": output}

    def _scripted_document(
        self, case, step_id, step, args, *, kind: str
    ) -> Optional[dict[str, Any]]:
        """A calibration case's scripted document result for a ``run_profile`` or
        ``wait_document`` step, resolved at once: ``{class, facts, sections?, key?}`` in
        the case's ``documents`` under the step id, where ``sections`` lists ``{class,
        pages, facts}`` as a processed document's do. None when the script names a
        document to process instead (``run_profile`` only), or nothing for the step."""
        from .documents import result_sections

        entry = ((self._script or {}).get("documents") or {}).get(step_id)
        if not isinstance(entry, Mapping) or "facts" not in entry:
            return None
        token = (args or {}).get("taskToken") if isinstance(args, Mapping) else None
        if not isinstance(token, str) or not token:
            raise ValueError(f"a {kind} step was invoked without a task token")
        document_class = str(entry.get("class") or "")
        wanted = str(step.get("documentClass") or "")
        if wanted and document_class.lower() != wanted.lower():
            raise self._script_error(
                f"the scripted document for {step_id} is of class "
                f"{document_class or 'none'}; the step waits for {wanted}"
            )
        key = str(entry.get("key") or f"calibration/{step_id}")
        facts = storable(dict(entry["facts"]))
        sections = storable(result_sections(entry.get("sections") or []))
        if kind == "wait_document":
            self.cases.append_event(
                case["caseId"],
                "wait_resolved",
                actor=SYSTEM,
                step_id=step_id,
                output={
                    "method": "calibration",
                    "documentKey": key,
                    "correlateBy": str(step.get("correlateBy") or ""),
                },
            )
        self.cases.append_event(
            case["caseId"],
            "document_result",
            actor=SYSTEM,
            step_id=step_id,
            output={
                "status": "COMPLETED",
                "class": document_class,
                "facts": facts,
                "sections": sections,
                "key": key,
                "label": str(step.get("title") or ""),
                "method": "calibration",
                "submission": "",
            },
        )
        output = {
            "status": "COMPLETED",
            "class": document_class,
            "facts": wire(facts),
            "sections": wire(sections),
            "documentKey": key,
        }
        self._resolve_token(token, {"status": "ok", "output": output})
        return {"status": "ok", "output": output}

    def _end_task(self, case_id: str, created: Mapping[str, Any]) -> bool:
        """End, unanswered, the task a ``task_created`` event made: take its token, so
        its item's result resumes nothing afterwards, and withdraw its review item as
        expired if it is open or claimed. False when neither was left to end: the
        item's result took the token first and resumes the step."""
        step_id = created["stepId"]
        taken = self._tasks().take_token(case_id, step_id, created["seq"]) is not None
        items = self.review_items
        live = items.live_case_item(case_id, step_id) if items is not None else None
        withdrawn = live is not None and items.expire_case_item(
            live.doc_key, live.cycle_id
        )
        return taken or withdrawn

    def _expire_task(
        self,
        case_id: str,
        step_id: str,
        title: str,
        reason: str,
        case: Optional[Mapping[str, Any]] = None,
    ) -> None:
        waiting = {e["stepId"]: e for e in live_tasks(self.cases.events(case_id))}
        created = waiting.get(step_id)
        if created is None or not self._end_task(case_id, created):
            return
        self.metrics.case_metric(
            case,
            "TasksExpired",
            1,
            TaskType=str(created["output"].get("taskType") or ""),
        )
        self.cases.append_event(
            case_id,
            "task_expired",
            actor=SYSTEM,
            step_id=step_id,
            title=title or created["title"],
            output={
                "taskId": task_id(case_id, step_id, created["seq"]),
                "reason": reason,
            },
        )
        self.cases.set_status(case_id, "running", waitingOn=None)

    def _task_timeout(self, case, step_id, step, args) -> dict[str, Any]:
        """The step's ``timeoutSeconds`` passed with no answer."""
        title = str(step.get("title") or "")
        self._expire_task(
            case["caseId"], step_id, title, "the step's timeoutSeconds passed", case
        )
        self.metrics.case_metric(case, "StepTimeouts", 1, StepKind="human_task")
        if self.metrics.for_case(case).enabled and self._refers_by_default(
            case, step_id, "timeout"
        ):
            self.metrics.case_metric(case, "DefaultRefer", 1)
        return {
            "status": "refer",
            "output": {},
            "reason": f"no answer to {title or step_id} within its time",
        }

    def _error(self, case, step_id, step, args) -> dict[str, Any]:
        error = (args or {}).get("error") if isinstance(args, Mapping) else None
        error = error if isinstance(error, Mapping) else {}
        code = str(error.get("Error") or "States.Unknown")[:128]
        message = str(error.get("Cause") or "")
        try:
            cause = json.loads(message)
            if isinstance(cause, Mapping):
                message = str(cause.get("errorMessage") or cause.get("errorType") or "")
        except ValueError:
            pass
        self.cases.append_event(
            case["caseId"],
            "error",
            actor=SYSTEM,
            step_id=step_id,
            output={
                "code": code,
                "message": message[:500],
                "stepType": step.get("type", ""),
            },
        )
        self._count_error(case, step_id, str(step.get("type") or ""), code)
        if step.get("type") == "human_task":
            self._expire_task(
                case["caseId"], step_id, "", f"the step failed ({code})", case
            )
        if step.get("type") == "wait_document" and self.waits is not None:
            # Timed out or failed: no document may resolve this wait afterwards.
            self.waits.cancel(case["caseId"], step_id)
        return {
            "status": "refer",
            "output": {},
            "reason": f"step {step_id} failed ({code})",
        }

    def _count_error(
        self, case: Mapping[str, Any], step_id: str, step_kind: str, code: str
    ) -> None:
        """An error the state machine caught: a timeout or an error, and a refer the
        definition does not name when the step names no target for it."""
        if not self.metrics.for_case(case).enabled:
            return
        timeout = code in TIMEOUT_CODES
        if timeout:
            self.metrics.case_metric(case, "StepTimeouts", 1, StepKind=step_kind)
        else:
            self.metrics.case_metric(
                case, "StepErrors", 1, StepKind=step_kind, ErrorCode=error_code(code)
            )
        if step_id and self._refers_by_default(
            case, step_id, "timeout" if timeout else "error"
        ):
            self.metrics.case_metric(case, "DefaultRefer", 1)

    # --- execution status -------------------------------------------------------------

    def execution_ended(self, detail: Mapping[str, Any]) -> Optional[str]:
        """An execution that failed, timed out or was aborted: the case it ran is marked
        failed with an ``error`` event, unless it already has a verdict. Returns the case
        id it marked, or None."""
        case_id = str(detail.get("name") or "")
        status = str(detail.get("status") or "")
        try:
            case = self.cases.get_case(case_id)
        except LookupError:
            return None
        if case["status"] in ("closed", "failed"):
            return None
        for created in live_tasks(self.cases.events(case_id)):
            if self._end_task(case_id, created):
                self.metrics.case_metric(
                    case,
                    "TasksExpired",
                    1,
                    TaskType=str(created["output"].get("taskType") or ""),
                )
        self.cases.append_event(
            case_id,
            "error",
            actor=SYSTEM,
            output={
                "code": f"Execution{status.title().replace('_', '')}",
                "message": str(detail.get("error") or "")[:128],
            },
        )
        self.cases.set_status(case_id, "failed", closedAt=now_iso())
        code = f"Execution{status.title().replace('_', '')}"
        self.metrics.case_metric(
            case, "StepErrors", 1, StepKind="execution", ErrorCode=error_code(code)
        )
        if self.metrics.for_case(case).enabled:
            self._count_ended(case, self.cases.events(case_id))
        calibration = case.get("calibration") or {}
        if calibration.get("runId"):
            self._calibration_store().record_result(
                str(calibration["runId"]),
                str(calibration["name"]),
                status="error",
                actual={"verdict": None},
                mismatches=[f"the execution {status.lower().replace('_', ' ')}"],
            )
        return case_id


def visit_of(step_id: str, entered_time: str) -> str:
    """The visit an accumulate step's entries are keyed on (``policies.entry_key``):
    the step id and the time its state was entered. Step Functions retries a task inside
    the same state entry, so every retried invoke carries the same entry time, while a
    second visit to the step (a loop back to it) enters the state again and gets a new
    one; the step id tells apart two steps entered at the same instant in parallel
    branches. Empty when the state machine sends no entry time (one compiled before it
    did), which keys the entry on the bare case id, as before."""
    return f"{step_id}#{entered_time}" if entered_time else ""


def _since_lookup(entries: Mapping[str, Any], known: Any, name: str) -> Decimal:
    """The sum of a case's entries in one total that its last accumulator lookup did not
    already see. ``known`` is the lookup's ``caseEntries``; None (a lookup recorded
    before it was kept) counts every entry of the case."""
    seen_keys = set((known or {}).get(name) or []) if known is not None else set()
    return sum(
        (Decimal(str(d)) for k, d in entries.items() if k not in seen_keys),
        start=Decimal(0),
    )


def _routed(step: Mapping[str, Any], args: Mapping[str, Any]) -> list[Any]:
    """The reason a refer verdict was routed to, after the reasons it declares: a step
    that refers with a reason (a refused document, a failed lookup) names it here, so
    the verdict says why rather than only what the definition wrote for every refer."""
    reason = args.get("routedReason")
    if str(step.get("verdict") or "") != "refer" or not isinstance(reason, str):
        return []
    if not reason.strip():
        return []
    return [{"rule": "workflow/routed", "text": reason[:500]}]


def record_refusal(
    cases: Any,
    metrics: Any,
    case: Mapping[str, Any],
    step_id: str,
    kind: str,
    title: str,
    reason: str,
    *,
    code: str = "StepRefused",
) -> None:
    """Record that a step referred because it could not do its work: an ``error``
    event with the code and the reason, and one ``StepErrors``. Skipped when the step
    already recorded an error of its own. ``reason`` names paths and rules, never a
    value. A failure here is logged: the refusal still routes the case."""
    case_id = str(case["caseId"])
    try:
        last = (cases.events(case_id) or [{}])[-1]
        if last.get("type") == "error" and last.get("stepId") == step_id:
            return  # the step recorded its own, more specific, error
        cases.append_event(
            case_id,
            "error",
            actor=SYSTEM,
            step_id=step_id,
            title=title,
            output={"code": code, "message": reason[:500], "stepType": kind},
        )
    except Exception:  # noqa: BLE001 - the refusal still routes the case
        logger.error(
            "workflow step %s: the refusal was not recorded", step_id, exc_info=True
        )
        return
    # One StepErrors per error event; the refer it causes is counted where it is routed.
    metrics.case_metric(
        case, "StepErrors", 1, StepKind=kind, ErrorCode=error_code(code)
    )


def _reason(parts: list[dict[str, Any]]) -> Optional[str]:
    """The text of a task's ``reason`` part, which its review item shows."""
    data = next((p["data"] for p in parts if p["type"] == "reason"), None)
    text = data.get("text") if isinstance(data, Mapping) else data
    return text[:2000] if isinstance(text, str) and text else None


def _reasons(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        return [{"text": value}]
    if isinstance(value, Mapping):
        return [dict(value)]
    if isinstance(value, list):
        return [{"text": v} if isinstance(v, str) else v for v in value]
    return [{"text": str(value)}]


def _missing(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    return [
        {"item": str(m.get("item", "")), "required_by": str(m.get("required_by", ""))}
        for m in value
        if isinstance(m, Mapping)
    ]


def _verdict_missing(value: Any, step_id: str) -> list[dict[str, str]]:
    """A verdict step's ``missing``: ``[{item, required_by}]``, as a decision step
    names a missing input, with ``required_by`` the step when not given. One object is
    a list of one, as JSONata gives a single match. Anything else refuses the verdict;
    the reason names no value."""
    if value is None:
        return []
    out: list[dict[str, str]] = []
    for entry in value if isinstance(value, list) else [value]:
        entry = entry if isinstance(entry, Mapping) else {}
        item, by = entry.get("item"), entry.get("required_by")
        if (
            not isinstance(item, str)
            or not item.strip()
            or (by is not None and not isinstance(by, str))
            or set(entry) - {"item", "required_by"}
        ):
            raise StepRefusal(
                "the verdict's missing must be a list of {item, required_by?} with "
                "text items"
            )
        out.append({"item": item, "required_by": by or step_id})
    return out


_KINDS = {
    "decision": StepRunner._decision,
    "decision_item": StepRunner._decision_item,
    "lookup": StepRunner._lookup,
    "accumulate": StepRunner._accumulate,
    "verdict": StepRunner._verdict,
    "refer": StepRunner._refer,
    "info_not_found": StepRunner._info_not_found,
    "error": StepRunner._error,
    "human_task": StepRunner._human_task,
    "task_timeout": StepRunner._task_timeout,
}
#: ``run_profile`` waits for a task token (``documents``); registered apart from the
#: kinds above, which answer in the invoke.
_KINDS["run_profile"] = StepRunner._run_profile


def _wait_document(self, case, step_id, step, args) -> dict[str, Any]:
    """Register the step's waiter and return; the task waits for its token, which the
    document correlator resolves (``correlation``)."""
    if self._script is not None:
        # A calibration case waits for nothing: the script's document answers at once.
        scripted = self._scripted_document(
            case, step_id, step, args, kind="wait_document"
        )
        if scripted is None:
            raise self._script_error(
                f"the calibration case has no scripted document for {step_id}"
            )
        return scripted
    if self.waits is None:
        raise RuntimeError("this stack cannot run wait_document steps")
    return self.waits.register(case, step_id, step, args)


#: ``wait_document`` waits for a task token too (``correlation``).
_KINDS["wait_document"] = _wait_document


def _action_kind(runner, case, step_id, step, args) -> dict[str, Any]:
    from .actions import OutboundRefused, run_action_step

    try:
        return run_action_step(runner, case, step_id, step, args)
    except OutboundRefused as refused:
        raise StepRefusal(refused.reason) from refused


def _agent_kind(runner, case, step_id, step, args) -> dict[str, Any]:
    from .actions import OutboundRefused
    from .agent_steps import run_agent_step

    try:
        return run_agent_step(runner, case, step_id, step, args)
    except OutboundRefused as refused:
        raise StepRefusal(refused.reason) from refused


#: ``action`` and ``agent`` steps (``actions``, ``agent_steps``).
_KINDS["action"] = _action_kind
_KINDS["agent"] = _agent_kind
