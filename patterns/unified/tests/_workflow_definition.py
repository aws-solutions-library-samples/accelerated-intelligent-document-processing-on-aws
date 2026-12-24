# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The workflow definition, and the analysis modules the structural tests share.

``statemachine/workflow.asl.json`` is read through the reachability generator's
own loader and walkers (``scripts/generate_hook_point_reachability.py``), so the
structural tests see the graph the generator derives its table from, and through
the input-shape analysis in ``scripts/tests/state_input_shapes.py``. Both live
outside any package, so they are loaded by path.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any, Iterator

PATTERN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PATTERN_ROOT.parents[1]

#: What the execution input holds: the document, the review block of a run that
#: follows a review, and the run plan. The queue processor writes nothing else.
EXECUTION_INPUT_KEYS = frozenset({"document", "review", "runPlan"})

#: The execution-input prefix every run-plan read starts with.
PLAN_PATH_PREFIX = "$$.Execution.Input.runPlan."

#: Where a state inside a section's child execution finds the document execution's
#: input. Each iteration of a DISTRIBUTED Map is a child execution whose
#: ``$$.Execution`` is its own, so ``ProcessSectionsDistributed``' ItemSelector
#: carries the document execution's input in the child's input under
#: ``execution_input``. The INLINE ``ProcessSections`` runs in the document's own
#: execution and needs no such key.
CHILD_EXECUTION_INPUT = "$$.Execution.Input.execution_input"

#: The run-plan prefix as a state inside a section's child execution reads it.
CHILD_PLAN_PATH_PREFIX = f"{CHILD_EXECUTION_INPUT}.runPlan."

#: Both spellings of a run-plan read, for ``str.startswith``.
PLAN_PATH_PREFIXES = (PLAN_PATH_PREFIX, CHILD_PLAN_PATH_PREFIX)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, f"cannot load {path}"
    module = importlib.util.module_from_spec(spec)
    # Registered before exec so the dataclass inside resolves its own module.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


GEN = _load(
    "workflow_definition_generator",
    REPO_ROOT / "scripts" / "generate_hook_point_reachability.py",
)
SHAPES = _load(
    "workflow_definition_shapes",
    REPO_ROOT / "scripts" / "tests" / "state_input_shapes.py",
)


def load_definition() -> dict[str, Any]:
    """The definition, with its CloudFormation placeholders neutralised."""
    return GEN.load_asl()


def all_states(definition: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """{qualified name: state} for every state, including those inside Maps.

    A nested state is qualified with its parents, as the generator names it:
    ``ProcessSections.ExtractionShardMap.ShardExtractionStep``.
    """
    return dict(GEN.walk_states(definition["States"]))


#: The word every state name carries in a section Map's DISTRIBUTED copy.
CHILD_WORD = "Child"

#: The leading words the naming rules (``test_state_names.py``) require a name to
#: start with; ``CHILD_WORD`` goes after one of them rather than before it.
_LEADING_WORDS = (
    "Check",
    "Post",
    "Pre",
    "Apply",
    "Mark",
    "Set",
    "Normalize",
    "Select",
    "Skip",
    "StartAt",
)

_CONTEXT_READ = re.compile(r"\$\$\.Execution\.(Id|Input)\b")


def child_state_name(name: str) -> str:
    """The name a state of an INLINE section processor has in its DISTRIBUTED copy."""
    for lead in _LEADING_WORDS:
        if name.startswith(lead) and name[len(lead) : len(lead) + 1].isupper():
            return f"{lead}{CHILD_WORD}{name[len(lead) :]}"
    return f"{CHILD_WORD}{name}"


def _processor_state_names(processor: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for name, state in processor["States"].items():
        names.add(name)
        for key in ("Iterator", "ItemProcessor"):
            if key in state:
                names |= _processor_state_names(state[key])
    return names


def distributed_processor(processor: dict[str, Any]) -> dict[str, Any]:
    """The processor a section Map's DISTRIBUTED copy runs, made from the INLINE one.

    Two changes, and nothing else. Every state name, and every mention of one, gains
    ``CHILD_WORD``, because Step Functions refuses two states of one name anywhere in
    a state machine (``DUPLICATE_STATE_NAME``). A Fail state's ``Error`` code is not a
    mention: it is what a reader matches on, so ``ExtractionShardMapFailed`` is the
    error of both copies. Every read of ``$$.Execution.Id`` or
    ``$$.Execution.Input`` becomes a read of ``execution_arn`` or ``execution_input``
    in the child's input, because in an INLINE iteration ``$$.Execution`` is the
    document's execution and in a child execution it is the child's own. The
    returned processor carries no ``ProcessorConfig``.
    """
    names = sorted(_processor_state_names(processor), key=len, reverse=True)
    mention = re.compile(
        r"(?<![A-Za-z0-9_])(" + "|".join(map(re.escape, names)) + r")(?![A-Za-z0-9_])"
    )

    def text(value: str) -> str:
        value = _CONTEXT_READ.sub(
            lambda m: (
                "$$.Execution.Input.execution_arn"
                if m.group(1) == "Id"
                else "$$.Execution.Input.execution_input"
            ),
            value,
        )
        return mention.sub(lambda m: child_state_name(m.group(1)), value)

    def convert(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                text(key): value
                if key == "Error" and isinstance(value, str)
                else convert(value)
                for key, value in node.items()
            }
        if isinstance(node, list):
            return [convert(value) for value in node]
        if isinstance(node, str):
            return text(node)
        return node

    return convert({k: v for k, v in processor.items() if k != "ProcessorConfig"})


def is_distributed(state: dict[str, Any]) -> bool:
    """A Map whose iterations run as child executions."""
    processor = state.get("ItemProcessor") or {}
    return (processor.get("ProcessorConfig") or {}).get("Mode") == "DISTRIBUTED"


def child_scoped(definition: dict[str, Any]) -> dict[str, str]:
    """{qualified name: qualified name of its Map} for every state in a child execution.

    A state belongs to the nearest DISTRIBUTED Map that contains it, because that
    Map's child execution is the one whose ``$$.Execution`` it sees. A state outside
    every DISTRIBUTED Map is absent: it runs in the document's execution.
    """
    scoped: dict[str, str] = {}

    def visit(states: dict[str, Any], prefix: str, owner: str | None) -> None:
        for name, state in states.items():
            qualified = f"{prefix}{name}"
            if owner is not None:
                scoped[qualified] = owner
            for key in ("Iterator", "ItemProcessor"):
                if key in state:
                    inner = qualified if is_distributed(state) else owner
                    visit(state[key]["States"], f"{qualified}.", inner)
            for branch in state.get("Branches") or []:
                visit(branch["States"], f"{qualified}.", owner)

    visit(definition["States"], "", None)
    return scoped


def execution_input_path(definition: dict[str, Any], qualified: str) -> str | None:
    """Where the state named ``qualified`` reads the document execution's input.

    ``$$.Execution.Input`` in the document's execution, and ``CHILD_EXECUTION_INPUT``
    in a child execution whose Map carries that input in its ItemSelector. ``None``
    in a child execution whose Map does not: the document execution's input cannot
    be read there.
    """
    owner = child_scoped(definition).get(qualified)
    if owner is None:
        return "$$.Execution.Input"
    selector = all_states(definition)[owner].get("ItemSelector") or {}
    return CHILD_EXECUTION_INPUT if "execution_input.$" in selector else None


def bare(qualified: str) -> str:
    """The state's own name, without the Maps that contain it."""
    return qualified.rsplit(".", 1)[-1]


def is_hook(state: dict[str, Any]) -> bool:
    """A Task that invokes the pipeline hooks dispatcher to run a point's hooks.

    A policy check (``policyCheck: true``) invokes the same function but runs no
    hook, so it is not a hook state, matching the generator's ``hook_states``.
    """
    parameters = state.get("Parameters") or {}
    function_name = parameters.get("FunctionName")
    return (
        state.get("Type") == "Task"
        and isinstance(function_name, str)
        and GEN.DISPATCHER_SUBSTITUTION in function_name
        and (parameters.get("Payload") or {}).get("policyCheck") is not True
    )


def strings(node: Any) -> Iterator[str]:
    """Every string value in a JSON fragment, keys excluded."""
    if isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from strings(item)
    elif isinstance(node, str):
        yield node


def ways_on(state: dict[str, Any], *, catches: bool = True) -> list[str]:
    """Every state this one can hand over to."""
    out = [state[key] for key in ("Next", "Default") if isinstance(state.get(key), str)]
    out += [rule["Next"] for rule in state.get("Choices") or [] if "Next" in rule]
    if catches:
        out += [catch["Next"] for catch in state.get("Catch") or [] if "Next" in catch]
    return out


def reachable_from(states: dict[str, Any], start: str) -> set[str]:
    """Every state of one scope reachable from ``start``, ``start`` included."""
    seen: set[str] = set()
    todo = [start]
    while todo:
        name = todo.pop()
        if name in seen or name not in states:
            continue
        seen.add(name)
        todo += ways_on(states[name])
    return seen


def first_work_after(states: dict[str, Any], start: str) -> set[str]:
    """The Task and Map states a run meets first after ``start``.

    Follows the ways on through Pass and Choice states and stops at each Task or
    Map. ``start`` itself is not counted. Catch edges are not followed: they
    leave a Task, and the walk stops at one.
    """
    found: set[str] = set()
    seen: set[str] = set()
    todo = ways_on(states[start], catches=False)
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        if states[name]["Type"] in ("Task", "Map"):
            found.add(name)
            continue
        todo += ways_on(states[name], catches=False)
    return found
