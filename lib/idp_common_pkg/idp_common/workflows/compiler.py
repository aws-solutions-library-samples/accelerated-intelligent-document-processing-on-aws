# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Compile an ``idp-workflow/1`` revision to Amazon States Language (SPEC section 5.1).

One revision becomes one Step Functions STANDARD state machine with
``QueryLanguage: JSONata``. ``compile`` is a pure function: it reads the definition and
returns the ASL as a dict, and it calls nothing.

**Bindings.** The definition language has four variables, and the compiler rewrites
exactly those four, nothing else:

* ``$context`` is the case context, held in a Step Functions variable named ``context``
  (inside a fork branch, a variable of the branch's own, because Step Functions refuses an
  inner scope that assigns an outer scope's variable);
* ``$input`` is the workflow input, ``$context.inputs``;
* ``$output``, in an export only, is the step's result, ``$states.result.output``;
* ``$item``, in the ``inputs`` of a decision with ``forEach`` only, is one item of its
  list, ``$states.input.value`` in the item task of the step's ``Map``.

``$states`` is not part of the definition language, and ``models.validate_definition``
refuses a definition that reads it.

**Data flow.** Every Lambda-backed step is a ``Task`` that invokes one step function with
the case id, the step id and kind, the step's definition (its expressions removed: Step
Functions would evaluate them), the step's evaluated expressions as ``args``, and the
context. The function answers ``{"status", "output", …}``. The task's ``Assign`` applies
the step's export when the status is ``ok`` (always as ``$merge([$context, export])``, so
an export can add or replace top-level keys but never remove one, and never the keys the
runtime owns), and a ``Choice`` routes on the status. The step function records the
exports it sees (``context_exported``) before each step, so replaying the case store gives
the execution's context. Each task also receives ``previousStepId``, the id of the last
step whose result or export was applied (a ``last_step`` variable, or a fork branch's
own), so the export is recorded under the step that made it. See
``docs/workflows-design.md``.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Optional, Union

from .models import (
    JSONATA,
    RESERVED_CONTEXT_KEYS,
    RULE_SET_LOOKUPS,
    AccumulateStep,
    DecisionStep,
    ForkStep,
    HumanTaskStep,
    LookupStep,
    RunProfileStep,
    SwitchStep,
    VerdictStep,
    WaitDocumentStep,
    WorkflowDefinition,
    _blank_literals,
    expression_body,
    sequence_writes,
    unshipped_steps,
)

#: Errors a Lambda invoke raises that succeed on retry, plus the name the step function
#: re-raises a transient cause under (``idp_common.utils.transient_errors``).
TRANSIENT_ERRORS = [
    "Lambda.ServiceException",
    "Lambda.AWSLambdaException",
    "Lambda.SdkClientException",
    "Lambda.TooManyRequestsException",
    "TransientError",
]
RETRY = [
    {
        "ErrorEquals": TRANSIENT_ERRORS,
        "IntervalSeconds": 2,
        "MaxAttempts": 6,
        "BackoffRate": 2.0,
        "JitterStrategy": "FULL",
    }
]

MAX_STATE_MACHINE_NAME = 80
REFER = "Refer"
INFO_NOT_FOUND = "InfoNotFound"
CLOSED = "Closed"
UNRECORDED = "Unrecorded"
#: Errors a fork branch raises to end the case from inside the branch.
BRANCH_REFER = "Workflow.Refer"
BRANCH_INFO_NOT_FOUND = "Workflow.InfoNotFound"
#: Errors the document signal function fails a ``run_profile`` task with
#: (``idp_common.workflows.documents``): the document ended in a failure status, or
#: it was still not processed at the step's deadline.
DOCUMENT_FAILED = "DocumentFailed"
DOCUMENT_TIMED_OUT = "DocumentTimedOut"
#: Items of a decision with ``forEach`` evaluated at once (SPEC section 5.1).
MAX_CONCURRENCY = 10

_TOKEN = re.compile(r"\$(context|input|output|item)(?![A-Za-z0-9_])")


class CompileError(ValueError):
    """A definition the compiler cannot turn into a state machine."""


def state_machine_name(
    stack_name: str, workflow_id: str, revision: int, *, draft: bool = False
) -> str:
    """``<stack>-wf-<workflowId>-r<n>``, or ``-d<n>`` for the state machine a calibration
    run compiles from a draft. Raises CompileError past Step Functions' 80."""
    name = f"{stack_name}-wf-{workflow_id}-{'d' if draft else 'r'}{int(revision)}"
    if len(name) > MAX_STATE_MACHINE_NAME:
        raise CompileError(
            f"the state machine name {name!r} is {len(name)} characters; Step Functions "
            f"allows {MAX_STATE_MACHINE_NAME}. Use a shorter workflow id"
        )
    return name


def rewrite(
    expression: str,
    context_var: str = "context",
    output: str = "$states.result.output",
    item: str = "$item",
) -> str:
    """The JSONata of a definition expression with its bindings rewritten, undelimited.
    ``output`` is what ``$output`` reads: the step's result in an export, the answered
    task's result (the state's input) in a task type's ``override.when``. ``item`` is
    what ``$item`` reads in the item task of a decision with ``forEach``; validation
    refuses ``$item`` anywhere else, where it is left as written."""
    body = expression_body(expression)
    code = _blank_literals(body)
    out, last = [], 0
    for match in _TOKEN.finditer(code):
        out.append(body[last : match.start()])
        name = match.group(1)
        if name == "context":
            out.append(f"${context_var}")
        elif name == "input":
            out.append(f"${context_var}.inputs")
        elif name == "item":
            out.append(item)
        else:
            out.append(output)
        last = match.end()
    out.append(body[last:])
    return "".join(out).strip()


def _jsonata(text: str) -> str:
    return "{% " + text + " %}"


def _literal(value: str) -> str:
    """A JSONata string literal for ``value``.

    Single-quoted when it can be, and a JSON string (double quotes, JSON escapes) when the
    value holds a single quote or a backslash: Step Functions' JSONata refuses ``\\'``
    inside a single-quoted string ("Unsupported escape sequence"), so a title such as
    "Wait for the vet's notes" cannot be single-quoted.
    """
    if "'" in value or "\\" in value:
        return json.dumps(value, ensure_ascii=False)
    return "'" + value + "'"


def _list(values: list[str]) -> str:
    return "[" + ", ".join(_literal(v) for v in values) + "]"


def _guarded(text: str) -> str:
    """An expression that is null rather than undefined when its value is absent."""
    return f"$exists({text}) ? {text} : null"


def _strip_expressions(value: Any) -> Any:
    """The step definition with every JSONata string removed: Step Functions evaluates
    any ``{% … %}`` string in ``Arguments``, and the evaluated values travel in ``args``."""
    if isinstance(value, dict):
        return {
            k: _strip_expressions(v)
            for k, v in value.items()
            if not (isinstance(v, str) and JSONATA.match(v))
            and not (k == "export" and isinstance(v, dict))
        }
    if isinstance(value, list):
        return [_strip_expressions(v) for v in value]
    return value


@dataclass
class _Scope:
    """One sequence of states: the top level, or one fork branch."""

    var: str
    states: dict[str, Any]
    ids: set[str]
    top: bool = True
    #: Prefix for the branch's own states (``<fork>.b<i>``); empty at the top level.
    prefix: str = ""
    #: Where a branch's last step goes.
    end: str = ""
    #: Context keys this branch writes, which the step function records; None at top.
    keys: Optional[list[str]] = None
    fails: dict[str, str] = field(default_factory=dict)
    #: The variable holding the id of the last step whose result or export was
    #: applied, passed to every task as ``previousStepId`` (a branch's own, as ``var``).
    last: str = "last_step"

    @property
    def ctx(self) -> str:
        return f"${self.var}"


class _Compiler:
    def __init__(
        self, definition: WorkflowDefinition, step_function_arn: str, name: str
    ):
        self.definition = definition
        self.arn = step_function_arn
        self.name = name
        self.branches = 0
        self.top = _Scope(
            var="context", states={}, ids={s.id for s in definition.steps}
        )
        self.unshipped = unshipped_steps(definition)

    # --- targets ----------------------------------------------------------------

    def _builtin(self, name: str) -> str:
        states = self.top.states
        if name in states:
            return name
        if name == CLOSED:
            states[CLOSED] = {"Type": "Succeed", "Comment": "The case has a verdict"}
        elif name == UNRECORDED:
            states[UNRECORDED] = {
                "Type": "Fail",
                "Comment": "Even the refer verdict could not be recorded",
                "Error": "Workflow.Unrecorded",
                "Cause": "the refer verdict could not be recorded in the case store",
            }
        elif name == REFER:
            states[REFER] = {}  # reserve the name before building (Catch targets)
            states[REFER] = self._task(
                self.top,
                step_id="",
                kind="refer",
                step={"verdict": "refer"},
                args={
                    "reason": _jsonata(
                        "$exists($states.input.reason) ? $states.input.reason : "
                        "'the case was referred'"
                    ),
                    "missing": _jsonata(_guarded("$states.input.missing")),
                },
                comment="Built-in refer verdict",
                next_=self._builtin(CLOSED),
                catch_next=self._builtin(UNRECORDED),
            )
        elif name == INFO_NOT_FOUND:
            states[INFO_NOT_FOUND] = {}
            states[INFO_NOT_FOUND] = self._task(
                self.top,
                step_id="",
                kind="info_not_found",
                step={"verdict": "info_not_found"},
                args={
                    "reason": _jsonata(_guarded("$states.input.reason")),
                    "missing": _jsonata(_guarded("$states.input.missing")),
                },
                comment="Built-in information-not-found verdict",
                next_=self._builtin(CLOSED),
                catch_next=self._builtin(REFER),
                catch_output=_jsonata(
                    "{'reason': 'the information-not-found verdict could not be "
                    "recorded: ' & $states.errorOutput.Error}"
                ),
            )
        return name

    def _branch_fail(self, scope: _Scope, which: str) -> str:
        name = f"{scope.prefix}.{'refer' if which == BRANCH_REFER else 'infonf'}"
        if name not in scope.states:
            scope.states[name] = {
                "Type": "Fail",
                "Comment": "Ends the case from inside a fork branch",
                "Error": which,
                "Cause": _jsonata("$string($states.input)"),
            }
        return name

    def _refer(self, scope: _Scope, step: Any = None, *, explicit: bool = True) -> str:
        if explicit and step is not None:
            target = getattr(step, "on_refer", "") or step.on_error
            if target:
                return target
        if not scope.top:
            return self._branch_fail(scope, BRANCH_REFER)
        refer = self.definition.refer
        if refer and (step is None or refer != step.id):
            return refer
        return self._builtin(REFER)

    def _error(self, scope: _Scope, step: Any) -> str:
        if step.on_error:
            return step.on_error
        if not scope.top:
            return self._branch_fail(scope, BRANCH_REFER)
        refer = self.definition.refer
        target = next((s for s in self.definition.steps if s.id == refer), None)
        # Only a terminal refer step: a refer step that can itself fail onward could
        # route a recurring error back into a loop.
        if isinstance(target, VerdictStep) and refer != step.id:
            return refer
        return self._builtin(REFER)

    def _info_not_found(self, scope: _Scope) -> str:
        if not scope.top:
            return self._branch_fail(scope, BRANCH_INFO_NOT_FOUND)
        return self._builtin(INFO_NOT_FOUND)

    # --- states -------------------------------------------------------------------

    def _task(
        self,
        scope: _Scope,
        *,
        step_id: str,
        kind: str,
        step: Mapping[str, Any],
        args: Union[str, Mapping[str, Any]],
        comment: str,
        next_: str,
        catch_next: str,
        catch_output: Optional[str] = None,
        assign: Optional[str] = None,
    ) -> dict[str, Any]:
        arguments: dict[str, Any] = {
            "caseId": _jsonata(f"{scope.ctx}.caseId"),
            "stepId": step_id,
            # Whose exports the step function records before this step runs.
            "previousStepId": _jsonata(f"${scope.last}"),
            "kind": kind,
            "step": dict(step),
            "args": args,
            "context": _jsonata(scope.ctx),
        }
        if scope.keys is not None:
            arguments["exportKeys"] = list(scope.keys)
        state: dict[str, Any] = {
            "Type": "Task",
            "Comment": comment,
            "Resource": self.arn,
            "Arguments": arguments,
            "Retry": copy.deepcopy(RETRY),
            "Catch": [
                {
                    "ErrorEquals": ["States.ALL"],
                    "Next": catch_next,
                    "Output": catch_output
                    or _jsonata("{'error': $states.errorOutput}"),
                }
            ],
            "Next": next_,
        }
        if assign:
            state["Assign"] = {scope.var: _jsonata(assign)}
        return state

    def _error_recorder(self, scope: _Scope, step: Any) -> str:
        name = f"{step.id}.error"
        fallback = (
            self._builtin(REFER)
            if scope.top
            else self._branch_fail(scope, BRANCH_REFER)
        )
        scope.states[name] = self._task(
            scope,
            step_id=step.id,
            kind="error",
            step={"type": step.type},
            args={"error": _jsonata(_guarded("$states.input.error"))},
            comment=f"Record the error in {step.id} before referring",
            next_=self._error(scope, step),
            catch_next=fallback,
            catch_output=_jsonata(
                "{'reason': 'the error could not be recorded: ' & $states.errorOutput.Error}"
            ),
        )
        return name

    def _merge_export(self, scope: _Scope, step: Any) -> list[str]:
        """The parts merged into the context when a step's export applies."""
        if step.export is None:
            return []
        c = scope.ctx
        restore = ", ".join(
            f"{_literal(k)}: {c}.{k}" for k in sorted(RESERVED_CONTEXT_KEYS)
        )
        return [f"({rewrite(step.export.as_, scope.var)})", "{" + restore + "}"]

    def _lambda_step(
        self, scope: _Scope, step: Any, next_: str, name: str = ""
    ) -> None:
        """The step's task (named ``name``, the step id unless given) and its route."""
        from .models import AGENT_OUTPUTS_KEY, ActionStep, AgentStep

        name = name or step.id
        c = scope.ctx
        result = "$states.result.output"
        ok_parts: list[str] = self._merge_export(scope, step)
        always: list[str] = []
        statuses: list[tuple[str, str]] = [("ok", next_)]
        if isinstance(step, DecisionStep):
            kind, args = (
                "decision",
                # With forEach, the items' results, as the step's Map passes them on.
                _jsonata("$states.input")
                if step.for_each
                else _jsonata(_guarded(f"({rewrite(step.inputs, scope.var)})")),
            )
            always.append(
                "{'decisions': $merge(["
                + f"{c}.decisions, "
                + "{"
                + f"{_literal(step.id)}: {result}"
                + "}])}"
            )
            statuses.append(("info_not_found", self._info_not_found(scope)))
        elif isinstance(step, LookupStep):
            kind, args = (
                "lookup",
                _jsonata(_guarded(f"({rewrite(step.args, scope.var)})")),
            )
            if step.service in RULE_SET_LOOKUPS:
                # Absent from the output of a record that names no rule set, so
                # the context keeps the one it has.
                ok_parts.append("{'ruleSet': " + f"{result}.ruleSet" + "}")
            statuses.append(
                ("not_found", step.on_not_found or self._info_not_found(scope))
            )
            statuses.append(("info_not_found", self._info_not_found(scope)))
        elif isinstance(step, AccumulateStep):
            kind, args = (
                "accumulate",
                _jsonata(_guarded(f"({rewrite(step.deltas, scope.var)})")),
            )
            ok_parts.append(
                "{'accumulators': $merge(["
                + f"{c}.accumulators, {result}.accumulators"
                + "])}"
            )
        elif isinstance(step, RunProfileStep):
            kind = "run_profile"
            args = {
                "document": _jsonata(
                    _guarded(f"({rewrite(step.document, scope.var)})")
                ),
                # The token the document signal function resolves the task with, and
                # when the state was entered, which a retried invoke shares and a
                # second visit to the step does not.
                "taskToken": _jsonata("$states.context.Task.Token"),
                "enteredTime": _jsonata("$states.context.State.EnteredTime"),
            }
            ok_parts += _document_parts(c, step)
            statuses.append(("info_not_found", self._info_not_found(scope)))
        elif isinstance(step, WaitDocumentStep):
            kind = "wait_document"
            args = {
                # As a run_profile step: the token the document correlator resolves
                # the task with, and the entry time a retried invoke shares.
                "taskToken": _jsonata("$states.context.Task.Token"),
                "enteredTime": _jsonata("$states.context.State.EnteredTime"),
            }
            ok_parts += _document_parts(c, step)
        elif isinstance(step, ActionStep):
            kind = "action"
            args = {
                "payload": _jsonata(_guarded(f"({rewrite(step.payload, scope.var)})")),
                # Shared by a retried invoke, new on a second visit: the step function
                # keys its idempotency on it.
                "enteredTime": _jsonata("$states.context.State.EnteredTime"),
            }
        elif isinstance(step, AgentStep):
            kind = "agent"
            # Exactly the declared paths, evaluated here, so the data a model sees is
            # what the definition says.
            args = _jsonata(
                "{'reads': {"
                + ", ".join(
                    f"{_literal(path)}: ({_guarded(_context_path(c, path))})"
                    for path in step.reads
                )
                + "}}"
            )
            held = f"{c}.{AGENT_OUTPUTS_KEY}"
            ok_parts.append(
                "{"
                + f"{_literal(AGENT_OUTPUTS_KEY)}: $append($exists({held}) ? {held} "
                + f": [], [{_literal(step.id)}])"
                + "}"
            )
        else:  # pragma: no cover - the caller dispatches only these kinds
            raise CompileError(f"step {step.id!r}: no task for {step.type}")
        ok_parts += always
        assign = None
        if ok_parts or always:
            ok = f"$merge([{', '.join([c, *ok_parts])}])" if ok_parts else c
            other = f"$merge([{', '.join([c, *always])}])" if always else c
            assign = (
                ok if ok == other else f"$states.result.status = 'ok' ? {ok} : {other}"
            )
        route = f"{step.id}.route"
        state = scope.states[name] = self._task(
            scope,
            step_id=step.id,
            kind=kind,
            step=_strip_expressions(
                step.model_dump(
                    by_alias=True, exclude_none=True, exclude_defaults=True, mode="json"
                )
            ),
            args=args,
            comment=step.title or step.id,
            next_=route,
            catch_next=self._error_recorder(scope, step),
            assign=assign,
        )
        # The next task records this step's export under this step's id.
        state.setdefault("Assign", {})[scope.last] = step.id
        if isinstance(step, AccumulateStep):
            # The visit the step function keys the step's entries on: a retried invoke
            # of this state shares it, a later visit to the step does not. It sits
            # beside ``args`` rather than in it, because ``args`` is the deltas object.
            state["Arguments"]["enteredTime"] = _jsonata(
                "$states.context.State.EnteredTime"
            )
        if isinstance(step, DecisionStep):
            # Which agent steps' exports this decision may read, for its trace.
            from .agent_steps import agent_sources

            sources = agent_sources(self.definition, step)
            if sources:
                state["Arguments"]["step"]["agentSources"] = sources
            if step.for_each:
                # The expression is gone (Step Functions would evaluate it); this says
                # that ``args`` holds the items' results.
                state["Arguments"]["step"]["forEach"] = True
        scope.states[route] = {
            "Type": "Choice",
            "Comment": f"Route on the outcome of {step.id}",
            "Choices": [
                {
                    "Condition": _jsonata(f"$states.input.status = {_literal(s)}"),
                    "Next": t,
                }
                for s, t in statuses
            ],
            "Default": self._refer(scope, step),
        }
        if isinstance(step, (RunProfileStep, WaitDocumentStep)):
            self._wait_for_document(scope, step)

    def _wait_for_document(
        self, scope: _Scope, step: Union[RunProfileStep, WaitDocumentStep]
    ) -> None:
        """Make a run_profile task wait for its task token (SPEC section 6.1).

        The step function submits the document and returns; the task waits until the
        document signal function sends the token's result, which has the shape the
        step function answers with, so the same ``Assign`` and route apply. The
        deadline is the step's ``timeoutSeconds``: a timeout (Step Functions' own, or
        the signal function's sweeper failing the token) is recorded and goes to the
        step's ``onTimeout``, else to refer. A failed document fails the token with
        ``DocumentFailed``, which the step's error recorder catches like any error.
        """
        state = scope.states[step.id]
        partition = self.arn.split(":")[1] if self.arn.count(":") >= 2 else "aws"
        state["Resource"] = f"arn:{partition}:states:::lambda:invoke.waitForTaskToken"
        state["Arguments"] = {"FunctionName": self.arn, "Payload": state["Arguments"]}
        state["TimeoutSeconds"] = int(step.timeout_seconds)
        name = f"{step.id}.timeout"
        fallback = (
            self._builtin(REFER)
            if scope.top
            else self._branch_fail(scope, BRANCH_REFER)
        )
        scope.states[name] = self._task(
            scope,
            step_id=step.id,
            kind="error",
            step={"type": step.type},
            args={"error": _jsonata(_guarded("$states.input.error"))},
            comment=(
                f"Record that the document {step.id} waits for did not arrive in time"
                if isinstance(step, WaitDocumentStep)
                else f"Record that the document of {step.id} was not processed in time"
            ),
            next_=step.on_timeout or self._refer(scope, step, explicit=False),
            catch_next=fallback,
            catch_output=_jsonata(
                "{'reason': 'the timeout could not be recorded: ' & $states.errorOutput.Error}"
            ),
        )
        state["Catch"].insert(
            0,
            {
                "ErrorEquals": ["States.Timeout", DOCUMENT_TIMED_OUT],
                "Next": name,
                "Output": _jsonata("{'error': $states.errorOutput}"),
            },
        )

    def _human_task(self, scope: _Scope, step: HumanTaskStep, next_: str) -> None:
        """A ``.waitForTaskToken`` Lambda task: the step function creates the task and
        returns; ``answerTask`` resumes the execution with ``SendTaskSuccess``, whose
        output is ``{status: ok, output: {answers, answeredBy, answeredAt,
        questionnaireVersion, drafts}}``. ``States.Timeout`` goes to a task that marks
        the task expired, then to ``onTimeout`` or the refer."""
        c = scope.ctx
        result = "$states.result.output"
        ok_parts = self._merge_export(scope, step)
        ok_parts.append(
            "{'answers': $merge(["
            + f"{c}.answers, "
            + "{"
            + f"{_literal(step.id)}: {result}.answers"
            + "}])}"
        )
        ok = f"$merge([{', '.join([c, *ok_parts])}])"
        args: Union[str, dict[str, Any]] = (
            _jsonata(_guarded(f"({rewrite(step.context, scope.var)})"))
            if step.context
            else {}
        )
        route = f"{step.id}.route"
        timeout = f"{step.id}.timeout"
        state = self._task(
            scope,
            step_id=step.id,
            kind="human_task",
            step=_strip_expressions(
                step.model_dump(
                    by_alias=True, exclude_none=True, exclude_defaults=True, mode="json"
                )
            ),
            args=args,
            comment=step.title or step.id,
            next_=route,
            catch_next=self._error_recorder(scope, step),
            assign=f"$states.result.status = 'ok' ? {ok} : {c}",
        )
        payload = state.pop("Arguments")
        payload["taskToken"] = _jsonata("$states.context.Task.Token")
        partition = self.arn.split(":")[1] if self.arn.startswith("arn:") else "aws"
        state["Resource"] = f"arn:{partition}:states:::lambda:invoke.waitForTaskToken"
        state["Arguments"] = {"FunctionName": self.arn, "Payload": payload}
        state["TimeoutSeconds"] = step.timeout_seconds
        state["Catch"].insert(
            0,
            {
                "ErrorEquals": ["States.Timeout"],
                "Next": timeout,
                "Output": _jsonata("{'error': $states.errorOutput}"),
            },
        )
        state["Assign"][scope.last] = step.id
        scope.states[step.id] = state
        task_type = self.definition.task_types.get(step.task_type)
        if task_type is not None and task_type.override is not None:
            state["Next"] = self._override(scope, step, task_type.override.when, route)
        fallback = (
            self._builtin(REFER)
            if scope.top
            else self._branch_fail(scope, BRANCH_REFER)
        )
        scope.states[timeout] = self._task(
            scope,
            step_id=step.id,
            kind="task_timeout",
            step={"type": step.type},
            args={"error": _jsonata(_guarded("$states.input.error"))},
            comment=f"No answer to {step.id} in time: the task expires",
            next_=step.on_timeout or self._refer(scope, step, explicit=False),
            catch_next=fallback,
            catch_output=_jsonata(
                "{'reason': 'the expired task could not be recorded: ' & "
                "$states.errorOutput.Error}"
            ),
        )
        scope.states[route] = {
            "Type": "Choice",
            "Comment": f"Route on the outcome of {step.id}",
            "Choices": [
                {"Condition": _jsonata("$states.input.status = 'ok'"), "Next": next_}
            ],
            "Default": self._refer(scope, step),
        }

    def _override(
        self, scope: _Scope, step: HumanTaskStep, when: str, route: str
    ) -> str:
        """The states between an answered task and its route that evaluate the task
        type's ``override.when`` and report it to the step function, which counts a
        ``ReviewerOverride`` metric when it is true. Both states pass the task's result
        through unchanged, and both catch everything and continue to the route: a
        condition that fails, or a failed invoke, never fails the case. A condition that
        fails is reported by the second state, so the step function logs it."""
        check, failed = f"{step.id}.override", f"{step.id}.override.error"
        condition = rewrite(when, scope.var, output="$states.input.output")
        described = {"type": step.type, "taskType": step.task_type}

        def invoke(args: dict[str, Any], comment: str, catch_output: str) -> dict:
            return {
                "Type": "Task",
                "Comment": comment,
                "Resource": self.arn,
                "Arguments": {
                    "caseId": _jsonata(f"{scope.ctx}.caseId"),
                    "stepId": step.id,
                    "kind": "task_override",
                    "step": dict(described),
                    "args": args,
                },
                "Output": _jsonata("$states.input"),
                "Retry": copy.deepcopy(RETRY),
                "Catch": [
                    {
                        "ErrorEquals": ["States.ALL"],
                        "Next": route,
                        "Output": _jsonata(catch_output),
                    }
                ],
                "Next": route,
            }

        scope.states[check] = invoke(
            {
                "override": _jsonata(
                    f"$states.input.status = 'ok' ? ({condition}) = true : false"
                )
            },
            f"Whether the answer to {step.id} overrides what the case routed",
            "{'error': $states.errorOutput, 'result': $states.input}",
        )
        scope.states[check]["Catch"][0]["Next"] = failed
        scope.states[failed] = invoke(
            {"error": _jsonata(_guarded("$states.input.error.Error"))},
            f"The override condition of {step.id} could not be evaluated",
            "$states.input.result",
        )
        scope.states[failed]["Output"] = _jsonata("$states.input.result")
        return check

    def _verdict(self, scope: _Scope, step: VerdictStep) -> None:
        args: dict[str, Any] = {}
        for name in ("amount", "reasons", "missing"):
            expression = getattr(step, name)
            if expression:
                args[name] = _jsonata(_guarded(f"({rewrite(expression, scope.var)})"))
        if step.verdict == "refer":
            # The reason the step routed here gave, when it referred with one.
            args["routedReason"] = _jsonata(
                "($states.input.status = 'refer' and $exists($states.input.reason))"
                " ? $states.input.reason : null"
            )
        scope.states[step.id] = self._task(
            scope,
            step_id=step.id,
            kind="verdict",
            step=_strip_expressions(
                step.model_dump(
                    by_alias=True, exclude_none=True, exclude_defaults=True, mode="json"
                )
            ),
            args=args,
            comment=step.title or f"Verdict {step.verdict}",
            next_=self._builtin(CLOSED),
            catch_next=self._error_recorder(scope, step),
        )

    def _switch(self, scope: _Scope, step: SwitchStep) -> None:
        assign = None
        parts = self._merge_export(scope, step)
        if parts:
            assign = {
                scope.var: _jsonata(f"$merge([{', '.join([scope.ctx, *parts])}])"),
                scope.last: step.id,
            }
        choices = []
        for case in step.cases:
            rule: dict[str, Any] = {
                "Condition": _jsonata(f"$boolean({rewrite(case.when, scope.var)})"),
                "Next": case.then,
            }
            if assign:
                rule["Assign"] = dict(assign)
            choices.append(rule)
        if step.default:
            default = step.default
        else:
            default = f"{step.id}.nomatch"
            scope.states[default] = {
                "Type": "Pass",
                "Comment": f"No case of {step.id} holds",
                "Output": {
                    "status": "refer",
                    "reason": f"no case of switch {step.id} holds",
                },
                "Next": self._refer(scope, step, explicit=False),
            }
        state: dict[str, Any] = {
            "Type": "Choice",
            "Comment": step.title or step.id,
            "Choices": choices,
            "Default": default,
        }
        if assign:
            state["Assign"] = dict(assign)
        scope.states[step.id] = state

    def _fork(self, scope: _Scope, step: ForkStep, next_: str) -> None:
        branches = []
        results = []
        documents_written: list[bool] = []
        for index, branch in enumerate(step.branches):
            self.branches += 1
            keys, _ = sequence_writes(branch.steps)
            keys.discard("decisions")
            decision_ids = [
                s.id for s in _walk_steps(branch.steps) if isinstance(s, DecisionStep)
            ]
            document_ids = [
                s.id
                for s in _walk_steps(branch.steps)
                if isinstance(s, (RunProfileStep, WaitDocumentStep))
                and s.id not in self.unshipped
            ]
            inner = _Scope(
                var=f"ctx_{self.branches}",
                states={},
                ids={s.id for s in branch.steps},
                top=False,
                prefix=f"{step.id}.b{index}",
                keys=sorted(keys),
                last=f"last_{self.branches}",
            )
            inner.end = f"{inner.prefix}.end"
            start = f"{inner.prefix}.start"
            inner.states[start] = {
                "Type": "Pass",
                "Comment": f"Branch {branch.name} of {step.id}: a context of its own",
                "Assign": {
                    inner.var: _jsonata(scope.ctx),
                    inner.last: _jsonata(f"${scope.last}"),
                },
                "Next": branch.steps[0].id,
            }
            self._sequence(inner, branch.steps)
            inner.states = _ordered(inner.states, branch.steps, first=[start])
            out = []
            if keys:
                out.append(
                    f"'exports': $sift({inner.ctx}, function($v, $k) "
                    + "{ $k in "
                    + _list(sorted(keys))
                    + " })"
                )
            if decision_ids:
                out.append(
                    f"'decisions': $sift({inner.ctx}.decisions, function($v, $k) "
                    + "{ $k in "
                    + _list(decision_ids)
                    + " })"
                )
            out += _branch_document_writes(inner.ctx, document_ids)
            documents_written.append(bool(document_ids))
            inner.states[inner.end] = {
                "Type": "Pass",
                "Comment": f"What branch {branch.name} writes",
                "Output": _jsonata("{" + ", ".join(out) + "}") if out else {},
                "End": True,
            }
            branches.append({"StartAt": start, "States": inner.states})
            results.append(f"$states.result[{index}]")
        c = scope.ctx
        merged = (
            f"$merge([{c}, "
            + ", ".join(f"{r}.exports" for r in results)
            + ", {'decisions': $merge(["
            + ", ".join([f"{c}.decisions", *(f"{r}.decisions" for r in results)])
            + "])}"
            + _join_document_writes(c, results, documents_written)
            + "])"
        )
        after = next_
        if step.export is not None:
            after = f"{step.id}.export"
            parts = self._merge_export(scope, step)
            scope.states[after] = {
                "Type": "Pass",
                "Comment": f"The export of {step.id}, over the joined context",
                "Assign": {
                    scope.var: _jsonata(f"$merge([{', '.join([c, *parts])}])"),
                    scope.last: step.id,
                },
                "Next": next_,
            }
        parse = _jsonata("$parse($states.errorOutput.Cause)")
        scope.states[step.id] = {
            "Type": "Parallel",
            "Comment": step.title or step.id,
            "Branches": branches,
            "Assign": {scope.var: _jsonata(merged), scope.last: step.id},
            "Catch": [
                {
                    "ErrorEquals": [BRANCH_INFO_NOT_FOUND],
                    "Next": self._info_not_found(scope),
                    "Output": parse,
                },
                {
                    "ErrorEquals": [BRANCH_REFER],
                    "Next": self._refer(scope, step),
                    "Output": parse,
                },
                {
                    "ErrorEquals": ["States.ALL"],
                    "Next": self._error_recorder(scope, step),
                    "Output": _jsonata("{'error': $states.errorOutput}"),
                },
            ],
            "Next": after,
        }

    def _for_each(self, scope: _Scope, step: DecisionStep, next_: str) -> None:
        """A decision with ``forEach``: an inline ``Map`` over the list, whose item task
        evaluates the decision on one item (``$item``), then ``<id>.join``, the step's
        task over the items' results, in order, with the route of any decision step.
        ``$append([], …)`` makes the list an array: JSONata gives one item as itself
        and none as nothing. The item tasks record no exports (``exportKeys`` is
        empty); the join does. A failed item fails the Map, whose Catch records the
        error and refers, as for any task."""
        join = f"{step.id}.join"
        self._lambda_step(scope, step, next_, name=join)
        static = dict(scope.states[join]["Arguments"]["step"])
        del static["forEach"]
        item = self._task(
            scope,
            step_id=step.id,
            kind="decision_item",
            step=static,
            args={
                "index": _jsonata("$states.input.index"),
                "inputs": _jsonata(
                    _guarded(
                        f"({rewrite(step.inputs, scope.var, item='$states.input.value')})"
                    )
                ),
            },
            comment=f"{step.title or step.id}, for one item",
            next_="",
            catch_next="",
        )
        del item["Next"], item["Catch"]
        item["End"] = True
        item["Arguments"]["exportKeys"] = []
        name = f"{step.id}.item"
        scope.states[step.id] = {
            "Type": "Map",
            "Comment": step.title or step.id,
            "Items": _jsonata(f"$append([], ({rewrite(step.for_each, scope.var)}))"),
            "ItemSelector": {
                "index": _jsonata("$states.context.Map.Item.Index"),
                "value": _jsonata("$states.context.Map.Item.Value"),
            },
            "MaxConcurrency": MAX_CONCURRENCY,
            "ItemProcessor": {
                "ProcessorConfig": {"Mode": "INLINE"},
                "StartAt": name,
                "States": {name: item},
            },
            "Catch": [
                {
                    "ErrorEquals": ["States.ALL"],
                    "Next": self._error_recorder(scope, step),
                    "Output": _jsonata("{'error': $states.errorOutput}"),
                }
            ],
            "Next": join,
        }

    def _unshipped(self, scope: _Scope, step: Any) -> None:
        scope.states[step.id] = {
            "Type": "Pass",
            "Comment": f"{step.type} steps do not run in this release",
            "Output": {
                "status": "refer",
                "reason": f"{self.unshipped[step.id]}, which this release does not run",
            },
            "Next": self._refer(scope, step, explicit=False),
        }

    def _sequence(self, scope: _Scope, steps: list[Any]) -> None:
        for index, step in enumerate(steps):
            following = steps[index + 1].id if index + 1 < len(steps) else scope.end
            next_ = step.next or following
            if step.id in self.unshipped:
                self._unshipped(scope, step)
            elif isinstance(step, VerdictStep):
                self._verdict(scope, step)
            elif isinstance(step, SwitchStep):
                self._switch(scope, step)
            elif isinstance(step, ForkStep):
                self._fork(scope, step, next_)
            elif isinstance(step, HumanTaskStep):
                self._human_task(scope, step, next_)
            elif isinstance(step, DecisionStep) and step.for_each:
                self._for_each(scope, step, next_)
            else:
                self._lambda_step(scope, step, next_)

    def compile(self) -> dict[str, Any]:
        start = {
            "Type": "Pass",
            "Comment": "The case context, as the case store folded it at case start",
            "Assign": {"context": _jsonata("$states.input"), "last_step": ""},
            "Next": self.definition.steps[0].id,
        }
        self.top.states["Start"] = start
        self._sequence(self.top, self.definition.steps)
        states = _ordered(self.top.states, self.definition.steps, first=["Start"])
        return {
            "Comment": (
                f"{self.name}: workflow {self.definition.id} "
                f"{self.definition.version}, compiled from idp-workflow/1"
            ),
            "QueryLanguage": "JSONata",
            "StartAt": "Start",
            "States": states,
        }


def refers_by_default(
    definition: WorkflowDefinition, step_id: str, path: str = "refer"
) -> bool:
    """Whether a step that ends in ``path`` reaches a refer the definition did not name.

    ``path`` is ``refer`` (the step's result routed to refer: its ``onRefer``, else its
    ``onError``), ``error`` (the step failed: its ``onError``) or ``timeout`` (its time
    passed: its ``onTimeout``). A step that names a target is explicit. One that names
    none refers by default at the top level (to the definition's ``refer`` step or the
    built-in refer, as ``_Compiler._refer`` and ``_error`` route it); inside a fork it
    ends its branch, and the fork routes that like a refer of its own, so the fork's
    ``onRefer`` or ``onError`` decides, outward to the top. False for a step id the
    definition does not have."""
    chain = _enclosing_forks(definition.steps, step_id, [])
    if chain is None:
        return False
    *forks, step = chain
    if path == "refer":
        explicit = getattr(step, "on_refer", "") or step.on_error
    elif path == "error":
        explicit = step.on_error
    else:
        explicit = getattr(step, "on_timeout", "")
    if explicit:
        return False
    return not any(getattr(f, "on_refer", "") or f.on_error for f in forks)


def _enclosing_forks(steps: list[Any], step_id: str, above: list[Any]):
    """The forks enclosing ``step_id``, outermost first, then the step; or None."""
    for step in steps:
        if step.id == step_id:
            return [*above, step]
        if isinstance(step, ForkStep):
            for branch in step.branches:
                found = _enclosing_forks(branch.steps, step_id, [*above, step])
                if found is not None:
                    return found
    return None


def _context_path(c: str, path: str) -> str:
    """A dotted context path as JSONata, each name quoted with backticks."""
    return c + "".join(f".`{name}`" for name in path.split("."))


def _document_parts(c: str, step: Union[RunProfileStep, WaitDocumentStep]) -> list[str]:
    """What a run_profile or wait_document step's result writes, as the case store's
    fold does on ``document_result``: ``facts.<stepId>``, and the step's entry in
    ``documents``."""
    result = "$states.result.output"
    entry = (
        "{"
        + f"'stepId': {_literal(step.id)}, 'key': {result}.documentKey, "
        + f"'class': {result}.class, 'label': {_literal(step.title)}, "
        + f"'status': {result}.status"
        + "}"
    )
    return [
        "{'facts': $merge(["
        + f"{c}.facts, "
        + "{"
        + f"{_literal(step.id)}: {result}.facts"
        + "}])}",
        "{'documents': $append(" + f"{c}.documents, [{entry}])" + "}",
    ]


def _branch_document_writes(ctx: str, ids: list[str]) -> list[str]:
    """The facts and documents a fork branch's run_profile steps wrote, for the join."""
    if not ids:
        return []
    return [
        f"'facts': $sift({ctx}.facts, function($v, $k) "
        + "{ $k in "
        + _list(ids)
        + " })",
        f"'documents': $append([], $filter({ctx}.documents, function($v) "
        + "{ $v.stepId in "
        + _list(ids)
        + " }))",
    ]


def _join_document_writes(c: str, results: list[str], written: list[bool]) -> str:
    """The part of a fork's join that merges its branches' document writes; empty
    when no branch runs a document, so the join of such a fork is unchanged."""
    mine = [r for r, w in zip(results, written) if w]
    if not mine:
        return ""
    documents = f"{c}.documents"
    for r in mine:
        documents = f"$append({documents}, {r}.documents)"
    return (
        ", {'facts': $merge(["
        + ", ".join([f"{c}.facts", *(f"{r}.facts" for r in mine)])
        + "]), 'documents': "
        + documents
        + "}"
    )


_SUFFIXES = ("", ".join", ".route", ".nomatch", ".export", ".error", ".timeout")
_LAST = (REFER, INFO_NOT_FOUND, CLOSED, UNRECORDED)


def _ordered(
    states: dict[str, Any], steps: list[Any], *, first: list[str]
) -> dict[str, Any]:
    """States in reading order: the start, each step with its helpers, then the rest."""
    names = [n for n in first if n in states]
    for step in steps:
        names += [step.id + s for s in _SUFFIXES if step.id + s in states]
    rest = [n for n in states if n not in names and n not in _LAST]
    names += rest + [n for n in _LAST if n in states]
    return {name: states[name] for name in names}


def _walk_steps(steps: list[Any]):
    for step in steps:
        yield step
        if isinstance(step, ForkStep):
            for branch in step.branches:
                yield from _walk_steps(branch.steps)


def compile(  # noqa: A001 - the module's one verb
    definition: Union[WorkflowDefinition, Mapping[str, Any]],
    *,
    step_function_arn: str,
    state_machine_name: str,
) -> dict[str, Any]:
    """The ASL of one revision. Pure: the same definition always gives the same ASL."""
    if not isinstance(definition, WorkflowDefinition):
        definition = WorkflowDefinition.model_validate(definition)
    return _Compiler(definition, step_function_arn, state_machine_name).compile()


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


def _targets(state: Mapping[str, Any]) -> list[str]:
    out = [state["Next"]] if "Next" in state else []
    if state.get("Type") == "Choice":
        out += [rule["Next"] for rule in state.get("Choices", [])]
        if "Default" in state:
            out.append(state["Default"])
    out += [catch["Next"] for catch in state.get("Catch", [])]
    return out


def structural_problems(asl: Mapping[str, Any]) -> list[str]:
    """What is structurally wrong with an ASL document: a missing start, a transition to a
    state outside its scope, an unreachable state, a state with no way out, a duplicate
    or over-long state name. Empty when none. JSONata is not checked."""
    problems: list[str] = []
    seen: dict[str, int] = {}

    def scope(body: Mapping[str, Any], where: str) -> None:
        states = body.get("States") or {}
        start = body.get("StartAt")
        if start not in states:
            problems.append(f"{where}StartAt {start!r} is not a state")
        for name, state in states.items():
            seen[name] = seen.get(name, 0) + 1
            if len(name) > 80:
                problems.append(f"{where}state name {name!r} is over 80 characters")
            kind = state.get("Type")
            ends = kind in ("Succeed", "Fail") or state.get("End") is True
            if not ends and not _targets(state):
                problems.append(f"{where}state {name!r} has no Next and does not end")
            if kind != "Choice" and "Next" in state and state.get("End"):
                problems.append(f"{where}state {name!r} has both Next and End")
            for target in _targets(state):
                if target not in states:
                    problems.append(
                        f"{where}state {name!r} goes to {target!r}, which is not in its scope"
                    )
            for index, branch in enumerate(state.get("Branches") or []):
                scope(branch, f"{where}{name} branch {index}: ")
            if "ItemProcessor" in state:
                scope(state["ItemProcessor"], f"{where}{name} items: ")
        reachable, todo = set(), [start]
        while todo:
            current = todo.pop()
            if current in reachable or current not in states:
                continue
            reachable.add(current)
            todo.extend(_targets(states[current]))
        for name in states:
            if name not in reachable:
                problems.append(f"{where}state {name!r} is unreachable")

    scope(asl, "")
    problems.extend(
        f"state name {name!r} is used {n} times" for name, n in seen.items() if n > 1
    )
    return problems


def dumps(asl: Mapping[str, Any]) -> str:
    """The ASL as Step Functions receives it."""
    return json.dumps(asl, ensure_ascii=False, separators=(",", ":"))
