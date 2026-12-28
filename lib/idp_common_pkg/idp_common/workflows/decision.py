# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a ``decision`` step does with an engine's answer.

A decision step names the decisions it ``required``. Each must succeed with a non-null
result. When one does not, the case never passes on it (D-10):

* the null traces back to an input value that was missing → ``info_not_found``, naming each
  missing item once and a decision that needed it;
* anything else (a FEEL error, an engine refusal, a decision that was not evaluated) →
  ``refer``, with the reason.

The outcome carries the ``decision_evaluated`` event the case store records: each decision
with the inputs it read, its result and the table rows it matched, so a later reprocess of
a document cannot change what the case was decided on (D-14).

A step with ``forEach`` applies these rules to each item of its list, and
``combine_items`` makes the step's outcome from the items' outcomes.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from ..decision_tables.kie import EngineRefusal, KieEngine, ModelEvaluation

Status = Literal["ok", "refer", "info_not_found"]


@dataclass
class DecisionStepOutcome:
    status: Status
    #: Decision name to result, for every decision the engine evaluated.
    outputs: dict[str, Any] = field(default_factory=dict)
    #: For ``info_not_found``: ``{"item": <input>, "required_by": <decision>}`` per
    #: missing input.
    missing: list[dict[str, str]] = field(default_factory=list)
    reason: str = ""
    #: The ``decision_evaluated`` case event.
    event: dict[str, Any] = field(default_factory=dict)


def _decision_events(evaluation: ModelEvaluation) -> dict[str, dict]:
    return {
        event["name"]: event
        for event in evaluation.trace
        if event.get("kind") == "decision" and "name" in event
    }


def _missing_inputs(
    name: str,
    events: dict[str, dict],
    given: Collection[str],
    seen: Optional[set[str]] = None,
) -> list[dict[str, str]]:
    """The input data, under decision ``name``, whose absence or null made it null.

    KIE skips a decision when an input it requires is absent from the context (not in
    ``given``) or a decision it requires was skipped or failed; a null input does not
    stop it. Under a skipped decision only those are causes, so an input beside them
    that is null by design is not one. Under an evaluated decision any null input may
    be the cause: the trace does not say which.
    """
    seen = seen if seen is not None else set()
    if name in seen:
        return []
    seen.add(name)
    event = events.get(name)
    if event is None:
        return []
    skipped = event.get("status") == "SKIPPED"
    found: list[dict[str, str]] = []
    for key, value in (event.get("inputs") or {}).items():
        if value is not None:
            continue
        if key in events:
            if not (skipped and events[key].get("status") == "SUCCEEDED"):
                found.extend(_missing_inputs(key, events, given, seen))
        elif not skipped or key not in given:
            found.append({"item": key, "required_by": name})
    return found


def interpret(
    evaluation: ModelEvaluation,
    *,
    required: list[str],
    model: str,
    inputs: Mapping[str, Any],
) -> DecisionStepOutcome:
    """Apply the required-output rules to an engine's evaluation."""
    events = _decision_events(evaluation)
    outputs = {name: output.result for name, output in evaluation.decisions.items()}
    event = {
        "type": "decision_evaluated",
        "model": model,
        "inputs_used": dict(inputs),
        "decisions": [
            {
                "name": name,
                "status": output.status,
                "result": output.result,
                "inputs": (events.get(name) or {}).get("inputs", {}),
                "matched_rules": evaluation.matched_rules(name),
                "messages": output.messages,
            }
            for name, output in evaluation.decisions.items()
        ],
    }

    missing: list[dict[str, str]] = []
    failures: list[str] = []
    for name in required:
        output = evaluation.decisions.get(name)
        if output is None:
            failures.append(f"required decision {name!r} was not evaluated")
            continue
        if output.status == "SUCCEEDED" and output.result is not None:
            continue
        gaps = _missing_inputs(name, events, inputs.keys())
        if gaps:
            for gap in gaps:
                if gap["item"] not in {m["item"] for m in missing}:
                    missing.append(gap)
        else:
            detail = (
                "; ".join(m.get("text", "") for m in output.messages)
                or "result is null"
            )
            failures.append(
                f"required decision {name!r} {output.status.lower()}: {detail}"
            )

    if failures:
        status: Status = "refer"
        reason = "; ".join(failures)
    elif missing:
        status = "info_not_found"
        reason = "a value a required decision needs is missing: " + ", ".join(
            sorted({gap["item"] for gap in missing})
        )
    else:
        status, reason = "ok", ""
    event["outcome"] = status
    if missing:
        event["missing"] = missing
    return DecisionStepOutcome(
        status=status, outputs=outputs, missing=missing, reason=reason, event=event
    )


def combine_items(results: list[Any]) -> dict[str, Any]:
    """The result of a decision with ``forEach`` from its items' results, in order.

    ``output`` is the list of each item's outputs. An item that refers refers the step;
    otherwise an item missing a value ends it in ``info_not_found``; otherwise, and for
    an empty list, the step is ``ok``. ``reason`` names each item with the step's
    status, and ``missing`` holds every item's gaps, once each, as one evaluation's
    outcome does."""
    items = [r if isinstance(r, Mapping) else {} for r in results]
    # Anything but ok or info_not_found refers: a step never passes on the unknown.
    statuses = [
        r.get("status") if r.get("status") in ("ok", "info_not_found") else "refer"
        for r in items
    ]
    status: Status = "ok"
    worst_first: tuple[Status, ...] = ("refer", "info_not_found")
    for worst in worst_first:
        if worst in statuses:
            status = worst
            break
    reasons = [
        f"item {index + 1} of {len(items)}: {item.get('reason') or 'no reason given'}"
        for index, (item, item_status) in enumerate(zip(items, statuses))
        if status != "ok" and item_status == status
    ]
    missing: list[dict[str, str]] = []
    for item in items:
        missing.extend(gap for gap in item.get("missing") or [] if gap not in missing)
    return {
        "status": status,
        "output": [
            r.get("output") if isinstance(r.get("output"), Mapping) else {}
            for r in items
        ],
        "reason": "; ".join(reasons),
        "missing": missing,
    }


def evaluate_decision_step(
    *,
    models: Mapping[str, str],
    inputs: Mapping[str, Any],
    required: list[str],
    decisions: Optional[list[str]] = None,
    model_name: str = "",
    model_ref: str = "",
    engine: Optional[KieEngine] = None,
) -> DecisionStepOutcome:
    """Evaluate a decision step's model against its inputs and apply the required-output rules.

    ``model_ref`` is what the step named (``ruleset:<name>`` or a workflow model) and is
    recorded with the event. An engine refusal or a model that does not compile refers.

    ``model_name`` is the key the model is stored under in ``models``. The engine finds a
    model by the namespace and name on its ``definitions`` element, which the key need
    not equal, so those are read from the keyed model and sent instead; a keyed model
    with no definitions name refers, naming the key.
    """
    engine = engine or KieEngine()
    namespace, engine_name = "", model_name
    if model_name and isinstance(models.get(model_name), str):
        from .dmn_guard import duplicate_identities, model_identity

        identity = model_identity(models[model_name])
        # An unreadable model goes to the engine under its key, which refuses it.
        if identity is not None:
            namespace, engine_name = identity
            # Both refused here, before any engine request: the reason says so.
            if not engine_name.strip():
                return _refused(
                    model_ref,
                    inputs,
                    "NO_MODEL_NAME",
                    f"the model {model_name!r} has no definitions name",
                    [],
                    reason="the model cannot be identified: NO_MODEL_NAME",
                )
            duplicates = duplicate_identities(models)
            shared = [
                key
                for key, earlier in duplicates.items()
                if model_name in (key, earlier)
            ]
            if shared:
                others = sorted(
                    {*shared, *(duplicates[k] for k in shared)} - {model_name}
                )
                return _refused(
                    model_ref,
                    inputs,
                    "DUPLICATE_MODEL_NAME",
                    f"the model {model_name!r} has the same namespace and "
                    f"definitions name as {', '.join(repr(o) for o in others)}",
                    [],
                    reason="the model cannot be identified: DUPLICATE_MODEL_NAME",
                )
    try:
        evaluation = engine.evaluate_model(
            models,
            inputs,
            decisions=decisions,
            namespace=namespace,
            model_name=engine_name,
        )
    except EngineRefusal as refusal:
        return _refused(model_ref, inputs, refusal.code, str(refusal), refusal.findings)
    return interpret(evaluation, required=required, model=model_ref, inputs=inputs)


def _refused(
    model_ref: str,
    inputs: Mapping[str, Any],
    code: str,
    message: str,
    findings: Any = None,
    *,
    reason: str = "",
) -> DecisionStepOutcome:
    return DecisionStepOutcome(
        status="refer",
        reason=reason or f"the decision engine refused the model: {code}",
        event={
            "type": "decision_evaluated",
            "model": model_ref,
            "inputs_used": dict(inputs),
            "outcome": "refer",
            "error": {"code": code, "message": message, "findings": findings},
        },
    )
