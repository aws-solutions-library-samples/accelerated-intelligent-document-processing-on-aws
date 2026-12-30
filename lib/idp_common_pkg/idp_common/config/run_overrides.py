# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Settings a routing rule changes for a run: the run it asks for, or this one.

A ``run_from`` action can carry ``overrides``: dotted configuration keys, and the
values the run that follows uses in place of its profile's. Model escalation is
the case they are for. Extraction runs on a small model, and a routing rule runs
the document again from extraction on a larger one::

    actions:
      - type: run_from
        start_at: extraction
        overrides:
          extraction.model: us.anthropic.claude-sonnet-5

An ``override`` action, in a table at a hook point, changes the same settings for
the steps still to run in this run, and runs nothing again::

    actions:
      - type: override
        overrides:
          summarization.enabled: false

Either way the overrides reach the steps on the document (``config_overrides``):
the queue processor sets a run's from its plan, and the routing step merges an
``override`` action's over them, key by key.

:data:`OVERRIDE_KEYS` is the allowlist, with the step each key belongs to. Its
readers:

- the save checks (``routing_validation``) and the run-time checks of the routing
  step and the workflow tracker, through :func:`override_problem`;
- the configuration loader (``idp_common.config.get_config``), which applies the
  overrides with :func:`apply_overrides` after the pinned revision loads.

A value is checked by the configuration model's own field (its type, its range
and its validators), so an override is held to what a saved profile is held to.
Model ids and numbers are not personal data. Logs still name the keys only.

This module imports the standard library and the run plan's models and step
list only at load. The configuration models are imported when a value is
checked.
"""

from __future__ import annotations

import logging
import math
import typing
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

from idp_common.run_plan.models import MAX_OVERRIDE_TEXT_BYTES, MAX_OVERRIDES
from idp_common.run_plan.steps import (
    ASSESSMENT,
    CLASSIFICATION,
    EXTRACTION,
    SUMMARIZATION,
    RunPlanError,
    position,
)

logger = logging.getLogger(__name__)

__all__ = [
    "KIND_COUNT",
    "KIND_FLAG",
    "KIND_MODEL",
    "KIND_NUMBER",
    "MAX_MODEL_ID_BYTES",
    "MAX_OVERRIDES",
    "OVERRIDE_KEYS",
    "ModelChoices",
    "OverrideKey",
    "apply_overrides",
    "hook_only_problem",
    "key_names",
    "override_key",
    "merged",
    "override_problem",
    "schema_model_choices",
    "skips_summarization",
]

#: A model id or ARN, in UTF-8 bytes. The run plan that carries the overrides
#: holds the same limit, and the limit on their number (``MAX_OVERRIDES``).
MAX_MODEL_ID_BYTES = MAX_OVERRIDE_TEXT_BYTES

#: How a value is written: a model id, a number, a whole number above 0, or a
#: true or false.
KIND_MODEL = "model"
KIND_NUMBER = "number"
KIND_COUNT = "count"
KIND_FLAG = "flag"


@dataclass(frozen=True)
class OverrideKey:
    """One setting an override can change."""

    #: The dotted configuration key, as ``config/models.py`` names it.
    key: str
    #: The step that reads it (an ``idp_common.run_plan.steps`` id).
    step: str
    kind: str


def _model_settings(step: str, prefix: str, *, max_tokens: bool) -> list[OverrideKey]:
    keys = [
        OverrideKey(f"{prefix}.model", step, KIND_MODEL),
        OverrideKey(f"{prefix}.temperature", step, KIND_NUMBER),
        OverrideKey(f"{prefix}.top_p", step, KIND_NUMBER),
        OverrideKey(f"{prefix}.top_k", step, KIND_NUMBER),
    ]
    if max_tokens:
        keys.append(OverrideKey(f"{prefix}.max_tokens", step, KIND_COUNT))
    return keys


#: The settings an override can change, in pipeline order: the model and
#: inference settings of classification (its ``combined`` strategy), extraction,
#: assessment (``extraction.confidence``) and summarization, and whether
#: summarization runs. Extraction has no ``max_tokens``: it always asks for the
#: model's maximum. Assessment is switched off through its mode, not an
#: ``enabled`` flag, so it has no switch here.
OVERRIDE_KEYS: tuple[OverrideKey, ...] = (
    *_model_settings(CLASSIFICATION, "classification.combined.llm", max_tokens=True),
    *_model_settings(EXTRACTION, "extraction", max_tokens=False),
    *_model_settings(ASSESSMENT, "extraction.confidence", max_tokens=False),
    *_model_settings(SUMMARIZATION, "summarization", max_tokens=True),
    OverrideKey("summarization.enabled", SUMMARIZATION, KIND_FLAG),
)

_KEYS_BY_NAME = {entry.key: entry for entry in OVERRIDE_KEYS}

#: Returns the model ids the stack offers for a model setting, or ``None`` when
#: it cannot say (no schema, or the setting has no list).
ModelChoices = Callable[[str], Optional[Sequence[str]]]


def override_key(key: str) -> Optional[OverrideKey]:
    """The allowlist entry for ``key``, or ``None`` when it is not on the list."""
    return _KEYS_BY_NAME.get(key)


def key_names(overrides: Optional[Mapping[str, Any]]) -> str:
    """The keys of ``overrides``, sorted and comma-separated, for a log line."""
    return ",".join(sorted(overrides or {})) or "-"


def _owner(key: str) -> tuple[Any, str]:
    """The configuration model that holds ``key``'s field, and the field's name.

    Walks ``IDPConfig``'s fields along the dotted key.

    Raises:
        KeyError: a part of the key is not a field of the model it is read in.
    """
    from pydantic import BaseModel

    from idp_common.config.models import IDPConfig

    model: Any = IDPConfig
    *parents, leaf = key.split(".")
    for name in parents:
        annotation = model.model_fields[name].annotation
        nested = [
            arg
            for arg in (annotation, *typing.get_args(annotation))
            if isinstance(arg, type) and issubclass(arg, BaseModel)
        ]
        if not nested:
            raise KeyError(name)
        model = nested[0]
    if leaf not in model.model_fields:
        raise KeyError(leaf)
    return model, leaf


def _value_problem(entry: OverrideKey, value: Any) -> str:
    """Why ``value`` cannot be ``entry``'s, as the end of a sentence.

    ``""`` when it can.
    """
    if entry.kind == KIND_MODEL:
        if not isinstance(value, str) or not value.strip():
            return "takes a model id"
        if value != value.strip():
            return "takes a model id without spaces around it"
        if len(value.encode("utf-8")) > MAX_MODEL_ID_BYTES:
            return f"takes a model id of at most {MAX_MODEL_ID_BYTES} bytes"
        from idp_common.config.retired_models import retirement_of

        retirement = retirement_of(value)
        if retirement is not None:
            return (
                f"names a model that reached end of life on {retirement['eol']}; "
                f"choose a current model"
            )
    elif entry.kind == KIND_FLAG:
        if not isinstance(value, bool):
            return "takes true or false"
    elif entry.kind == KIND_COUNT:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            return "takes a whole number above 0"
    elif (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        return "takes a number"

    from pydantic import ValidationError

    model, leaf = _owner(entry.key)
    try:
        model.model_validate({leaf: value})
    except ValidationError as error:
        # The message only: pydantic's text of the error would repeat the value.
        details = "; ".join(str(problem["msg"]) for problem in error.errors())
        return f"is not valid: {details}"
    except ValueError as error:
        return f"is not valid: {error}"
    return ""


def _steps_from(start: int) -> list[str]:
    """The steps with a setting on the allowlist, from position ``start`` on."""
    steps: list[str] = []
    for entry in OVERRIDE_KEYS:
        if position(entry.step) >= start and entry.step not in steps:
            steps.append(entry.step)
    return steps


def override_problem(
    overrides: Any,
    start_at: str,
    *,
    model_choices: Optional[ModelChoices] = None,
    stage: Optional[str] = None,
) -> str:
    """Why ``overrides`` cannot apply to a run from ``start_at``; ``""`` if they can.

    Checked, in this order: that they map keys to values, at most
    :data:`MAX_OVERRIDES` of them; that each key is on the allowlist; that it
    belongs to ``start_at`` or a later step, which the run does; and that its value
    has the right type and passes the configuration model's field. A model id is
    refused when it reached end of life, and, with ``model_choices``, when the
    stack does not offer it for that setting.

    ``stage`` is given for an ``override`` action, whose table runs at that hook
    stage: ``start_at`` is then the first step still to run there, and a key of an
    earlier step is refused as a step that has run.

    The answer is a sentence fragment that starts in lower case, for the caller
    to place. It names keys and never a value, except a model the stack does not
    offer, which ``model_choices`` alone checks.
    """
    if not isinstance(overrides, Mapping):
        return "overrides map setting keys to values"
    if len(overrides) > MAX_OVERRIDES:
        return (
            f"the action has {len(overrides)} overrides; the limit is {MAX_OVERRIDES}"
        )
    try:
        start = position(start_at)
    except RunPlanError:
        start = None
    for key, value in overrides.items():
        entry = override_key(key) if isinstance(key, str) else None
        if entry is None:
            return (
                f"'{key}' is not a setting an override can change; the settings "
                f"are {', '.join(item.key for item in OVERRIDE_KEYS)}"
            )
        if start is not None and position(entry.step) < start and stage:
            return (
                f"'{key}' is a setting of {entry.step}, which has run by {stage}; "
                f"an override there changes "
                f"{', '.join(_steps_from(start)) or 'no step'}, and a run_from "
                f"action can run {entry.step} again"
            )
        if start is not None and position(entry.step) < start:
            return (
                f"'{key}' is a setting of {entry.step}, which comes before "
                f"{start_at}, so the run does not do it again; start at "
                f"{entry.step} or remove the override"
            )
        problem = _value_problem(entry, value)
        if problem:
            return f"the override '{key}' {problem}"
        if entry.kind == KIND_MODEL and model_choices is not None:
            offered = model_choices(key)
            if offered is not None and value not in offered:
                return (
                    f"the override '{key}' names '{value}', which is not a model "
                    f"this deployment offers for that setting"
                )
    return ""


def hook_only_problem(config: Any, overrides: Optional[Mapping[str, Any]]) -> str:
    """Why a run under ``config`` cannot take ``overrides``; ``""`` when it can.

    A hook-only profile (``model_routing.require_lambda_hook``) promises that every
    model call goes through a LambdaHook, and an override must not break that.
    Starts in lower case, as :func:`override_problem`'s answer does.
    """
    from idp_common.config.hook_only import override_violations

    found = override_violations(config, overrides)
    if not found:
        return ""
    return (
        f"the profile the run uses is hook-only, and the overrides would break "
        f"that: {'; '.join(violation.message.rstrip('.') for violation in found)}"
    )


def apply_overrides(config: Any, overrides: Optional[Mapping[str, Any]]) -> Any:
    """``config`` with ``overrides`` applied, validated as a whole configuration.

    ``config`` is an ``IDPConfig``. With no overrides it is returned as it is.
    Otherwise its dump gets each value at its dotted key and is validated again,
    so the model's validators see the run's configuration. The input is not
    changed.

    Raises:
        ConfigurationValidationError: a key is not on the allowlist, a value is
            refused, or the configuration is hook-only and the overrides would call
            a model without the hook. The message names the keys and not the
            values, except for a model id a hook-only profile refuses.
    """
    if not overrides:
        return config
    from pydantic import ValidationError

    from idp_common.config.configuration_manager import ConfigurationValidationError

    for key, value in overrides.items():
        entry = override_key(key)
        if entry is None:
            raise ConfigurationValidationError(
                f"'{key}' is not a setting an override can change"
            )
        problem = _value_problem(entry, value)
        if problem:
            raise ConfigurationValidationError(f"The override '{key}' {problem}")
    problem = hook_only_problem(config, overrides)
    if problem:
        raise ConfigurationValidationError(f"{problem[:1].upper()}{problem[1:]}")
    data = config.model_dump(mode="python")
    for key, value in overrides.items():
        *parents, leaf = key.split(".")
        node = data
        for name in parents:
            child = node.get(name)
            if not isinstance(child, dict):
                child = node[name] = {}
            node = child
        node[leaf] = value
    try:
        return type(config).model_validate(data)
    except ValidationError as error:
        details = "; ".join(
            f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
            for problem in error.errors()
        )
        raise ConfigurationValidationError(
            f"The overrides {key_names(overrides)} do not apply to the "
            f"configuration: {details}"
        ) from None


def merged(
    earlier: Optional[Mapping[str, Any]], later: Optional[Mapping[str, Any]]
) -> dict[str, Any]:
    """``later`` over ``earlier``, key by key: the overrides a run applies after an
    ``override`` action. Neither input is changed."""
    return {**dict(earlier or {}), **dict(later or {})}


def skips_summarization(overrides: Optional[Mapping[str, Any]]) -> bool:
    """Whether ``overrides`` turn summarization off for the run.

    The state machine then skips the step, as it skips a step a run plan skips,
    and the summarization hook does not fire.
    """
    return (overrides or {}).get("summarization.enabled") is False


def schema_model_choices(schema: Any, key: str) -> Optional[list[str]]:
    """The ``enum`` the configuration schema lists for a model setting.

    ``schema`` is the Schema configuration record as a dict: the JSON schema the
    stack writes at deployment, its model lists already filtered for the Region.
    ``None`` when the schema has no list there.
    """
    node = schema
    for part in key.split("."):
        properties = node.get("properties") if isinstance(node, dict) else None
        node = properties.get(part) if isinstance(properties, dict) else None
        if node is None:
            return None
    enum = node.get("enum") if isinstance(node, dict) else None
    if not isinstance(enum, list):
        return None
    return [choice for choice in enum if isinstance(choice, str)]
