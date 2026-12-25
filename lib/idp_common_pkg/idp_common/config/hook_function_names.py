# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The function-name rule for the functions a profile's model calls go to, at save time.

A LambdaHook model (``model_lambda_hook_arn``) and a decision model whose backend
is ``lambda`` (``endpoint``) name a Lambda function the pipeline's own roles
invoke, and the stack lets them invoke only functions named with the
``GENAIIDP-`` prefix. The invoking code refuses any other name when it makes the
call (``bedrock.client.validate_lambda_hook_arn`` and
``decision_model.invoker.DecisionModelInvoker``), which on its own means a
profile naming one is accepted, saved, and then fails on its first document.

:func:`check_hook_function_names` applies the same two rules when a profile is
saved, so the save is refused instead, naming each setting. Only a value the
save sets or changes is checked: a value already stored is left to the call-time
check, so a profile saved before this rule existed stays editable. A save
that writes somewhere new compares with what is stored there (Save as Default
with ``default``, Save as Profile with its ``copyOf`` source or else
``default``), so a value carried over is checked, which keeps it from
spreading. The API applies it to every save mode except two: a revision
restore and a Reset to default are the ways back from a bad profile and are
not held to it.
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional, Tuple

from pydantic import BaseModel

from .configuration_manager import ConfigurationValidationError
from .models import ExternalModelConfig, IDPConfig

#: The declared field a LambdaHook model names its function in.
_LAMBDA_HOOK_FIELD = "model_lambda_hook_arn"

#: Decision-model backends whose ``endpoint`` is a Lambda function.
_LAMBDA_BACKENDS = ("", "lambda")


class HookFunctionNameError(ConfigurationValidationError):
    """A save names a function the pipeline may not invoke.

    The message names every setting and why. A ``ConfigurationValidationError``,
    so the API reports it to the caller as a validation refusal, verbatim.
    """


def _targets(value: Any, path: str) -> Iterator[Tuple[str, str, str]]:
    """``(path, kind, value)`` for every set function reference under ``value``.

    ``kind`` is ``"hook"`` or ``"decision"``. Recurses through declared model
    fields, and through lists and dicts of models, as ``admin_settings`` does.
    """
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            child = getattr(value, name, None)
            child_path = f"{path}.{name}" if path else name
            if name == _LAMBDA_HOOK_FIELD:
                if isinstance(child, str) and child.strip():
                    yield child_path, "hook", child
            elif (
                name == "endpoint"
                and isinstance(value, ExternalModelConfig)
                and isinstance(child, str)
                and child.strip()
            ):
                backend = str(getattr(value, "backend", "") or "").strip().lower()
                if backend in _LAMBDA_BACKENDS:
                    yield child_path, "decision", child
            else:
                yield from _targets(child, child_path)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            if isinstance(item, BaseModel):
                yield from _targets(item, f"{path}[{i}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, BaseModel):
                yield from _targets(item, f"{path}.{key}")


def _references(config: Optional[IDPConfig]) -> Dict[str, Tuple[str, str]]:
    return {
        path: (kind, ref)
        for path, kind, ref in _targets(
            config if config is not None else IDPConfig(), ""
        )
    }


def _problem(kind: str, ref: str) -> Optional[str]:
    """Why ``ref`` cannot be invoked, or ``None``. The call-time rules, reused."""
    if kind == "hook":
        from idp_common.bedrock.client import validate_lambda_hook_arn

        try:
            validate_lambda_hook_arn(ref)
        except ValueError as e:
            return str(e)
        return None
    from idp_common.decision_model.invoker import FUNCTION_NAME_PREFIX, function_name

    name = function_name(ref)
    if name.startswith(FUNCTION_NAME_PREFIX):
        return None
    return (
        f"Lambda function name must start with '{FUNCTION_NAME_PREFIX}'. "
        f"Got function name: '{name}' from '{ref}'"
    )


def hook_function_name_problems(
    before: Optional[IDPConfig], after: IDPConfig
) -> List[str]:
    """``"<path>: <reason>"`` for each function reference ``after`` sets or changes
    that the pipeline could not invoke, sorted by path. ``before`` of ``None`` is
    the built-in defaults.
    """
    old = _references(before)
    problems = []
    for path, (kind, ref) in sorted(_references(after).items()):
        if old.get(path, (None, None))[1] == ref:
            continue
        reason = _problem(kind, ref)
        if reason is not None:
            problems.append(f"{path}: {reason}")
    return problems


def check_hook_function_names(before: Optional[IDPConfig], after: IDPConfig) -> None:
    """Raise :class:`HookFunctionNameError` when :func:`hook_function_name_problems`
    finds any."""
    problems = hook_function_name_problems(before, after)
    if problems:
        raise HookFunctionNameError(
            "These settings name a function the pipeline cannot invoke: "
            + "; ".join(problems)
        )
