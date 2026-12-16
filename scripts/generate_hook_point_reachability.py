#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Derive which pipeline hook points each processing mode reaches, from the ASL.

`patterns/unified/statemachine/workflow.asl.json` is the only authority on which
hook points a document actually passes through: the `CheckProcessingMode`
Choice splits the graph into a BDA branch and a Pipeline branch, and three of the
seven hook points (`postOcr`, `postClassification`, `postExtraction`) exist only
on the Pipeline side. A hook registered at one of those while the configuration
sets `use_aws_blueprints: true` can never fire — including its `onError: fail` gate (#982).

The graph starts at a second Choice, `CheckRunPlan`, which sends a run whose plan
names a later step straight to that step. The table describes a run from the
beginning (that Choice's `Default`), which is the run that reaches the most hook
points: a run that starts later reaches a subset of its mode's set. That subset
claim is asserted here, per rule, so a start entry cannot be added that fires a
hook the table says its mode does not have.

Three components need that table, and none of them can read the ASL at runtime:

* `patterns/unified/src/pipeline_hooks_function/` — the dispatcher, packaged
  boto3-only, with the ASL outside its CodeUri.
* `feature-platform/main-stack-extensions/lambdas/register_feature_hooks/` —
  likewise boto3-only, and in a different nested stack entirely.
* `lib/idp_common_pkg/idp_common/config/` — the config-write validation path,
  which runs inside the API resolvers and the CLI.

So the table is GENERATED into each of them as an identical Python module and
committed. A hardcoded list of three names would go stale silently the moment a
hook point is added or moved — the same class of defect as the bug it guards
against — which is why `patterns/unified/tests/test_hook_point_reachability.py`
re-derives the table from the ASL on every test run and fails if any committed
copy differs. Run this script when that test fails:

    python3 scripts/generate_hook_point_reachability.py           # rewrite copies
    python3 scripts/generate_hook_point_reachability.py --check   # CI-style check
    python3 scripts/generate_hook_point_reachability.py --print   # stdout only
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parents[1]
ASL_PATH = REPO_ROOT / "patterns" / "unified" / "statemachine" / "workflow.asl.json"

# Every committed copy of the generated module. All are byte-identical.
TARGETS = (
    Path("patterns/unified/src/pipeline_hooks_function/hook_point_reachability.py"),
    Path(
        "feature-platform/main-stack-extensions/lambdas/register_feature_hooks/"
        "hook_point_reachability.py"
    ),
    Path("lib/idp_common_pkg/idp_common/config/hook_point_reachability.py"),
)

# The ASL carries CloudFormation substitutions, and a NUMERIC field
# (`TimeoutSeconds`) needs its placeholder UNQUOTED, which makes the raw file
# invalid JSON. The leading `"` anchors the match to a KEY's closing quote so
# only a placeholder standing where a bare JSON value goes is replaced — without
# it the pattern also matches inside a string, turning
# `"arn:${Partition}:states:::lambda:invoke"` into `"arn: 1:states:..."`.
_UNQUOTED_PLACEHOLDER_RE = re.compile(r'"\s*:\s*\$\{[^}]+\}')

# The dispatcher Lambda's ARN substitution. A hook state is identified by the
# FUNCTION it invokes, not by its name, so a renamed or newly nested hook state
# is still found.
DISPATCHER_SUBSTITUTION = "PipelineHooksDispatcherLambdaArn"

# The Choice variable that selects the processing mode. Finding the router by the
# variable it switches on rather than by state name means a rename cannot
# silently turn this into "no router, no table".
ROUTER_VARIABLE = "$.document.use_bda"

# The execution-input path the run-plan dispatcher switches on. The dispatcher is
# found by this variable and by being the graph's `StartAt`, not by its name.
PLAN_START_VARIABLE = "$$.Execution.Input.runPlan.startAt"

# Entry ids that exist in Pipeline mode only start with this.
PIPELINE_ENTRY_PREFIX = "pipeline."


def load_asl(path: Path = ASL_PATH) -> dict[str, Any]:
    """Parse the ASL with its CloudFormation placeholders neutralised."""
    return json.loads(_UNQUOTED_PLACEHOLDER_RE.sub('": 1', path.read_text()))


def walk_states(states: dict[str, Any], scope: str = "") -> Iterator[tuple[str, dict]]:
    """Yield (qualified name, state) for every state, including nested ones.

    A state inside a Map's `ItemProcessor`/`Iterator` or a Parallel branch is
    qualified with its parent's name — `ProcessSections.PostExtractionHook` —
    because that is where `PostExtractionHook` lives.
    """
    for name, state in states.items():
        yield f"{scope}{name}", state
        for key in ("Iterator", "ItemProcessor"):
            nested = state.get(key)
            if isinstance(nested, dict) and isinstance(nested.get("States"), dict):
                yield from walk_states(nested["States"], f"{scope}{name}.")
        for index, branch in enumerate(state.get("Branches") or []):
            if isinstance(branch.get("States"), dict):
                yield from walk_states(branch["States"], f"{scope}{name}[{index}].")


def hook_states(asl: dict[str, Any]) -> dict[str, str]:
    """{qualified state name: hookPoint} for every dispatcher Task in the graph."""
    found: dict[str, str] = {}
    for qualified, state in walk_states(asl["States"]):
        parameters = state.get("Parameters") or {}
        function_name = parameters.get("FunctionName")
        if state.get("Type") != "Task" or not isinstance(function_name, str):
            continue
        if DISPATCHER_SUBSTITUTION not in function_name:
            continue
        payload = parameters.get("Payload") or {}
        if payload.get("policyCheck") is True:
            # A policy check reads configuration and invokes no hook; it is reached
            # only from the hook state of the same point, so it adds nothing to
            # which points a branch reaches and is not a hook state.
            continue
        point = payload.get("hookPoint")
        if not isinstance(point, str):
            raise SystemExit(
                f"hook state {qualified} declares no literal hookPoint in its "
                f"Payload, so its hook point cannot be derived from the graph"
            )
        found[qualified] = point
    return found


def reachable(
    states: dict[str, Any],
    start: str,
    scope: str = "",
    blocked: frozenset[str] = frozenset(),
) -> set[str]:
    """Qualified names of every state reachable from `start`.

    Follows `Next`, `Default`, `Choices[*].Next` and `Catch[*].Next`. Entering a
    Map or Parallel executes its nested states, so a reached parent contributes
    its children too. `blocked` names states the walk must not enter — used to
    stop a branch walk from re-entering the mode router and picking up the OTHER
    branch, which would make the whole table vacuously "everything reaches
    everything".
    """
    seen: set[str] = set()
    queue = [start]
    while queue:
        name = queue.pop()
        if name in seen or name in blocked or name not in states:
            continue
        seen.add(name)
        state = states[name]
        for key in ("Next", "Default"):
            if isinstance(state.get(key), str):
                queue.append(state[key])
        for choice in state.get("Choices") or []:
            if isinstance(choice.get("Next"), str):
                queue.append(choice["Next"])
        for catcher in state.get("Catch") or []:
            if isinstance(catcher.get("Next"), str):
                queue.append(catcher["Next"])

    reached: set[str] = set()
    for name in seen:
        reached.add(f"{scope}{name}")
        state = states[name]
        for key in ("Iterator", "ItemProcessor"):
            nested = state.get(key)
            if isinstance(nested, dict) and isinstance(nested.get("States"), dict):
                reached |= reachable(
                    nested["States"], nested["StartAt"], f"{scope}{name}."
                )
        for index, branch in enumerate(state.get("Branches") or []):
            if isinstance(branch.get("States"), dict):
                reached |= reachable(
                    branch["States"], branch["StartAt"], f"{scope}{name}[{index}]."
                )
    return reached


def _is_bda_rule(choice: dict[str, Any]) -> bool:
    """True for the Choice rule that sends `use_aws_blueprints: true` documents to BDA.

    The COMPARATOR and its value are part of the match, not just the variable.
    Matching on the variable alone would read an inverted router
    (`BooleanEquals: false -> OCRStep`) as "this rule is the BDA branch", label the
    Pipeline branch "bda", and hand the Blueprint mode all seven hook points — silently
    reopening #982 with a green generator.
    """
    return (
        choice.get("Variable") == ROUTER_VARIABLE
        and choice.get("BooleanEquals") is True
    )


def find_router(states: dict[str, Any]) -> str:
    """The one Choice state that routes on `use_aws_blueprints` being true.

    Uniqueness is asserted, not assumed. Taking the first match would let a SECOND
    such Choice — "run this extra step only in Blueprint mode" is a plausible edit — be
    adopted as the router if it happened to be ordered first, and its two sides are
    not the processing-mode branches: the table would then hand Blueprint mode the three
    step-specific points and reopen #982 by a different door than the comparator
    check closes.
    """
    matches = [
        name
        for name, state in states.items()
        if state.get("Type") == "Choice"
        and any(_is_bda_rule(choice) for choice in state.get("Choices") or [])
    ]
    if not matches:
        raise SystemExit(
            f"no Choice state has a rule `{ROUTER_VARIABLE} BooleanEquals true`; the "
            f"processing-mode router moved, was renamed, or was rewritten with a "
            f"different comparator, and the reachability table cannot be derived"
        )
    if len(matches) > 1:
        raise SystemExit(
            f"{len(matches)} Choice states switch on `{ROUTER_VARIABLE} "
            f"BooleanEquals true` ({', '.join(sorted(matches))}); the processing-mode "
            f"router is ambiguous, so which branch a hook point belongs to cannot be "
            f"derived. If one of these is a mode-gated step rather than the router, "
            f"give it a distinguishable shape (or teach this script which is which)."
        )
    return matches[0]


def _variables(rule: dict[str, Any]) -> set[str]:
    """Every `Variable` a Choice rule reads, through `And`, `Or` and `Not`."""
    found: set[str] = set()
    if isinstance(rule.get("Variable"), str):
        found.add(rule["Variable"])
    for key in ("And", "Or"):
        for member in rule.get(key) or []:
            found |= _variables(member)
    if isinstance(rule.get("Not"), dict):
        found |= _variables(rule["Not"])
    return found


def _entry_id(rule: dict[str, Any]) -> str | None:
    """The entry id a dispatcher rule matches: what it compares `startAt` with."""
    if rule.get("Variable") == PLAN_START_VARIABLE and isinstance(
        rule.get("StringEquals"), str
    ):
        return rule["StringEquals"]
    for member in rule.get("And") or []:
        entry = _entry_id(member)
        if entry is not None:
            return entry
    return None


def find_dispatcher(asl: dict[str, Any]) -> str | None:
    """The run-plan dispatcher: `StartAt`, when every rule of it reads the plan.

    `None` for a graph that starts at an ordinary state. A `StartAt` Choice that
    reads the plan in some rules and something else in others is refused: which
    of its ways on is "a run from the beginning" would be a guess, and the whole
    table hangs on that.
    """
    start = asl["States"].get(asl["StartAt"]) or {}
    if start.get("Type") != "Choice":
        return None
    reads = [_variables(rule) for rule in start.get("Choices") or []]
    if not any(PLAN_START_VARIABLE in variables for variables in reads):
        return None
    if not all(variables == {PLAN_START_VARIABLE} for variables in reads):
        raise SystemExit(
            f"the StartAt Choice {asl['StartAt']} reads `{PLAN_START_VARIABLE}` in "
            f"some rules and other variables in others, so it is not purely the "
            f"run-plan dispatcher and where a run from the beginning starts cannot "
            f"be derived. Keep the dispatcher's rules on the plan's start alone."
        )
    return asl["StartAt"]


def dispatcher_rules(asl: dict[str, Any], dispatcher: str) -> dict[str, str]:
    """{entry id: target state} for every rule of the run-plan dispatcher."""
    rules: dict[str, str] = {}
    for rule in asl["States"][dispatcher].get("Choices") or []:
        entry = _entry_id(rule)
        if entry is None or not isinstance(rule.get("Next"), str):
            raise SystemExit(
                f"a rule of the run-plan dispatcher {dispatcher} does not compare "
                f"`{PLAN_START_VARIABLE}` with a string, or has no Next, so the "
                f"entry it stands for cannot be read"
            )
        if entry in rules:
            raise SystemExit(
                f"the run-plan dispatcher {dispatcher} has two rules for the entry "
                f"`{entry}`; only the first could ever match"
            )
        rules[entry] = rule["Next"]
    return rules


def check_plan_entries(
    asl: dict[str, Any],
    dispatcher: str,
    hooks: dict[str, str],
    always_scope: set[str],
    bda_scope: set[str],
    pipeline_scope: set[str],
) -> None:
    """Fail generation when a start entry would fire a hook its mode lacks.

    The table is derived from a run from the beginning. It stays true for a run
    that starts later only if such a run reaches a SUBSET of the hook states its
    mode reaches, and never starts at a hook or runs the hook that precedes the
    mode choice (it would work on a document that hook has not seen as its first
    step, or see it twice). Each of those is asserted per rule.
    """
    states = asl["States"]
    hook_names = set(hooks)
    before_the_router = {name for name in hook_names if name in always_scope}
    pipeline_hooks = {name for name in hook_names if name in pipeline_scope}
    shared_hooks = pipeline_hooks & {name for name in hook_names if name in bda_scope}
    for entry, target in dispatcher_rules(asl, dispatcher).items():
        if target in hook_names:
            raise SystemExit(
                f"the run-plan dispatcher {dispatcher} sends the entry `{entry}` "
                f"straight to the hook state {target}. A run must not start at a "
                f"hook: start it at the step, and let the step's hook follow."
            )
        reached = {name for name in reachable(states, target) if name in hook_names}
        early = sorted(reached & before_the_router)
        if early:
            raise SystemExit(
                f"a run that starts at the entry `{entry}` ({target}) can reach "
                f"{', '.join(early)}, which only a run from the beginning passes "
                f"(it is ahead of the processing-mode choice)."
            )
        allowed = (
            pipeline_hooks if entry.startswith(PIPELINE_ENTRY_PREFIX) else shared_hooks
        )
        extra = sorted(reached - allowed)
        if extra:
            mode = (
                "Pipeline mode reaches"
                if entry.startswith(PIPELINE_ENTRY_PREFIX)
                else "both processing modes reach"
            )
            raise SystemExit(
                f"a run that starts at the entry `{entry}` ({target}) can reach "
                f"{', '.join(extra)}, which is not among the hook states {mode}. "
                f"The reachability table would then tell a BDA configuration that "
                f"a hook cannot run when a planned run fires it. An entry that "
                f"exists in Pipeline mode only has an id starting with "
                f"`{PIPELINE_ENTRY_PREFIX}`."
            )


def derive(asl: dict[str, Any]) -> dict[str, Any]:
    """The reachability table: hook states and hook points, per processing mode.

    A mode's scope is the walk from where a run from the beginning starts, with
    the OTHER branch's entry state blocked. That start is `StartAt`, or the
    `Default` of the run-plan dispatcher when the graph starts at one
    (`find_dispatcher`); the dispatcher's rules are not followed, and
    `check_plan_entries` asserts instead that a run entering through one reaches
    no hook state outside its mode's scope.
    That phrasing answers the question every consumer actually asks — "does
    this mode reach this point?" — rather than the narrower "what is reachable from
    the branch entry", which by construction excludes everything upstream of the
    Choice and would report `preprocessing` as unreachable in both modes.

    It is also the only phrasing that survives an edge back into a pre-router state
    (a `Catch` on a branch state routing to `PreprocessingHook`, say). Defining
    "always run" by SUBTRACTION — from `StartAt` minus the branches, or minus the
    router's own reachable set — empties on such an edge, which would drop
    `preprocessing` from both modes and make the consumers refuse a gating hook at
    the one point that always runs.

    `always_states` does not feed `render()` — the generated module needs only the
    per-mode sets. It is derived here (by blocking the router itself) because it is
    the claim the docs make about `preprocessing` being the one point both modes
    execute, and `patterns/unified/tests/test_hook_point_reachability.py` asserts it
    against this graph.
    """
    states = asl["States"]
    router = find_router(states)
    hooks = hook_states(asl)
    bda_entry = next(
        choice["Next"] for choice in states[router]["Choices"] if _is_bda_rule(choice)
    )
    # The Pipeline branch is the router's Default. A router rewritten with an
    # explicit `BooleanEquals: false` rule and no Default is legal ASL, and a bare
    # KeyError here would say nothing about what to do; the table genuinely cannot be
    # derived without knowing where the non-BDA documents go.
    if not isinstance(states[router].get("Default"), str):
        raise SystemExit(
            f"the processing-mode router {router} has no string `Default`, so the "
            f"Pipeline branch entry is unknown. If the router now names both branches "
            f"with explicit rules, teach this script to read the non-BDA rule instead "
            f"of Default."
        )
    pipeline_entry = states[router]["Default"]
    dispatcher = find_dispatcher(asl)
    start = asl["StartAt"]
    if dispatcher is not None:
        if not isinstance(states[dispatcher].get("Default"), str):
            raise SystemExit(
                f"the run-plan dispatcher {dispatcher} has no string `Default`, so "
                f"where a run without a plan starts is unknown"
            )
        start = states[dispatcher]["Default"]

    always_scope = reachable(states, start, blocked=frozenset({router}))
    bda_scope = reachable(states, start, blocked=frozenset({pipeline_entry}))
    pipeline_scope = reachable(states, start, blocked=frozenset({bda_entry}))
    if dispatcher is not None:
        check_plan_entries(
            asl, dispatcher, hooks, always_scope, bda_scope, pipeline_scope
        )

    def state_names(scope: set[str]) -> list[str]:
        return sorted(name for name in hooks if name in scope)

    def points(scope: set[str]) -> set[str]:
        return {point for name, point in hooks.items() if name in scope}

    return {
        "router": router,
        "dispatcher": dispatcher,
        "start": start,
        "plan_entries": (
            dispatcher_rules(asl, dispatcher) if dispatcher is not None else {}
        ),
        "entries": {"bda": bda_entry, "pipeline": pipeline_entry},
        "always_states": state_names(always_scope),
        "states_by_mode": {
            "bda": state_names(bda_scope),
            "pipeline": state_names(pipeline_scope),
        },
        "points_by_mode": {
            "bda": sorted(points(bda_scope)),
            "pipeline": sorted(points(pipeline_scope)),
        },
        "all_points": sorted(set(hooks.values())),
    }


def _frozenset_literal(values: list[str], indent: str) -> str:
    inner = "".join(f'{indent}        "{v}",\n' for v in values)
    return (
        f"frozenset(\n{indent}    {{\n{inner}{indent}    }}\n{indent})"
        if values
        else "frozenset()"
    )


def _tuple_literal(values: list[str], indent: str) -> str:
    inner = "".join(f'{indent}    "{v}",\n' for v in values)
    return f"(\n{inner}{indent})" if values else "()"


def render(table: dict[str, Any]) -> str:
    """The generated module source. Identical in every target directory."""
    router = table["router"]
    bda_entry = table["entries"]["bda"]
    pipeline_entry = table["entries"]["pipeline"]
    start = table["start"]
    walk_start = (
        f"`{start}` (where a run without a run plan starts: the\n"
        f"Default of the `{table['dispatcher']}` Choice)"
        if table.get("dispatcher")
        else "the state machine's `StartAt`"
    )
    planned_runs = (
        "\nA run whose plan starts at a later step enters after some of these points and\n"
        "reaches a subset of its mode's set; the generator fails if a start entry could\n"
        "reach a hook state outside it.\n"
        if table.get("dispatcher")
        else ""
    )
    rows = "\n".join(
        f"#   {point:<20} bda={'yes' if point in table['points_by_mode']['bda'] else 'NO '}"
        f"  pipeline={'yes' if point in table['points_by_mode']['pipeline'] else 'NO '}"
        for point in table["all_points"]
    )
    return f'''# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Which pipeline hook points each processing mode actually reaches.

GENERATED FILE — do not edit. Regenerate with:

    python3 scripts/generate_hook_point_reachability.py

Derived from patterns/unified/statemachine/workflow.asl.json. Each mode's set is
the walk from {walk_start} with the OTHER branch of the
`{router}` Choice (`{ROUTER_VARIABLE} BooleanEquals true`
-> `{bda_entry}`; Default -> `{pipeline_entry}`)
blocked, descending into any Map or Parallel. So a hook point ahead of the Choice
is reported under BOTH modes, which is what a caller asking "does this mode reach
this point?" needs.
{planned_runs}
{rows}

BDA performs OCR, classification and extraction inside one Bedrock Data
Automation invocation, so the BDA branch has no separate step to hook after and
the three step-specific points do not exist there. A hook registered at one of
them under `use_aws_blueprints: true` never runs, and neither does its `onError: fail`
gate — the dispatcher is never invoked, so nothing raises and nothing appears in
the execution history (#982). Callers use :func:`unreachable_hook_points` to say
so at registration time and at runtime instead of leaving it silent.
"""

from __future__ import annotations

# Hook `Task` states each branch reaches, qualified by their enclosing Map where
# there is one. Informational: the point sets below are what callers act on, but
# these names are what a reader checks against the state machine in the console.
HOOK_STATES_BY_MODE = {{
    "bda": {_tuple_literal(table["states_by_mode"]["bda"], "    ")},
    "pipeline": {_tuple_literal(table["states_by_mode"]["pipeline"], "    ")},
}}

# Hook points invoked in each mode. Mode names are this module's own labels for
# the two sides of the `{router}` Choice.
HOOK_POINTS_BY_MODE = {{
    "bda": {_frozenset_literal(table["points_by_mode"]["bda"], "    ")},
    "pipeline": {_frozenset_literal(table["points_by_mode"]["pipeline"], "    ")},
}}

# Every hook point the state machine invokes in at least one mode.
ALL_HOOK_POINTS = {_frozenset_literal(table["all_points"], "")}


def processing_mode(use_bda: bool) -> str:
    """This module's label for the branch `{ROUTER_VARIABLE}` selects."""
    return "bda" if use_bda else "pipeline"


def reachable_hook_points(use_bda: bool) -> frozenset[str]:
    """Hook points the chosen branch invokes."""
    return HOOK_POINTS_BY_MODE[processing_mode(use_bda)]


def unreachable_hook_points(use_bda: bool) -> frozenset[str]:
    """Hook points that exist in the OTHER branch but not in this one.

    A hook registered at one of these cannot run in this mode. Empty for a mode
    that reaches every point.
    """
    return ALL_HOOK_POINTS - reachable_hook_points(use_bda)
'''


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit non-zero if any committed copy is stale; write nothing",
    )
    parser.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="print the generated module to stdout; write nothing",
    )
    args = parser.parse_args(argv)

    source = render(derive(load_asl()))
    if args.print_only:
        sys.stdout.write(source)
        return 0

    stale: list[str] = []
    for target in TARGETS:
        path = REPO_ROOT / target
        current = path.read_text() if path.exists() else None
        if current == source:
            continue
        stale.append(str(target))
        if not args.check:
            path.write_text(source)

    if args.check:
        if stale:
            sys.stderr.write(
                "hook-point reachability table is stale in:\n"
                + "".join(f"  {t}\n" for t in stale)
                + "regenerate with: python3 scripts/generate_hook_point_reachability.py\n"
            )
            return 1
        sys.stdout.write("hook-point reachability table is up to date\n")
        return 0

    if stale:
        sys.stdout.write("updated:\n" + "".join(f"  {t}\n" for t in stale))
    else:
        sys.stdout.write("already up to date\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
