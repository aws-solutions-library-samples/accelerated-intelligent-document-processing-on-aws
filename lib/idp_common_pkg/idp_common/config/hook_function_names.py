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
saved, so the save is refused instead, naming each setting. On an edit of a
profile that already exists only a value the save sets or changes is checked: a
value already stored is left to the call-time check, so a profile saved before
this rule existed stays editable. Save as Default compares with the stored
``default``, so a value it would carry into ``default`` is checked there.

A save that creates a profile is checked in full instead
(:func:`check_new_profile_hook_function_names`): every function the new profile
names, including one copied unchanged from another profile with Save as
Profile's ``copyOf``. That is what keeps a stored name from spreading to new
profiles through those saves (a Reset to default onto a new name copies
``default`` as it is). The configuration manager applies it to every save that creates a
profile, whoever makes it (the web UI, the SDK and the CLI); the API's write
guard applies the changed-only rule to every save mode except two. A revision
restore and a Reset to default are the ways back from a bad profile and are held
to neither.
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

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


def _problems(
    before: Optional[IDPConfig],
    after: IDPConfig,
    *,
    changed_only: bool,
    sources: Sequence[Tuple[str, Optional[IDPConfig]]] = (),
) -> List[str]:
    old = _references(before) if changed_only else {}
    stored = [(name, _references(config)) for name, config in sources if config]
    problems = []
    for path, (kind, ref) in sorted(_references(after).items()):
        if changed_only and old.get(path, (None, None))[1] == ref:
            continue
        reason = _problem(kind, ref)
        if reason is None:
            continue
        held_by = [
            name for name, refs in stored if refs.get(path, (None, None))[1] == ref
        ]
        if held_by:
            names = ", ".join(f"'{name}'" for name in held_by)
            reason += (
                f" (unchanged from profile {names}, where an Admin can correct it)"
            )
        problems.append(f"{path}: {reason}")
    return problems


def hook_function_name_problems(
    before: Optional[IDPConfig], after: IDPConfig
) -> List[str]:
    """``"<path>: <reason>"`` for each function reference ``after`` sets or changes
    that the pipeline could not invoke, sorted by path. ``before`` of ``None`` is
    the built-in defaults.
    """
    return _problems(before, after, changed_only=True)


def new_profile_hook_function_name_problems(
    after: IDPConfig, sources: Sequence[Tuple[str, Optional[IDPConfig]]] = ()
) -> List[str]:
    """``"<path>: <reason>"`` for every function reference in ``after`` that the
    pipeline could not invoke, whether or not a save changed it, sorted by path.

    ``sources`` are ``(profile name, stored configuration)`` pairs the new profile
    was built from (``default``, a ``copyOf`` source). A reason whose value is the
    same in one of them names it, because the caller may not have set it and may
    not be allowed to change it there.
    """
    return _problems(None, after, changed_only=False, sources=sources)


def check_hook_function_names(before: Optional[IDPConfig], after: IDPConfig) -> None:
    """Raise :class:`HookFunctionNameError` when :func:`hook_function_name_problems`
    finds any."""
    problems = hook_function_name_problems(before, after)
    if problems:
        raise HookFunctionNameError(
            "These settings name a Lambda function the pipeline cannot invoke, "
            "because the pipeline may invoke only functions whose name starts "
            "with 'GENAIIDP-': " + "; ".join(problems)
        )


def check_new_profile_hook_function_names(
    profile: str,
    after: IDPConfig,
    sources: Sequence[Tuple[str, Optional[IDPConfig]]] = (),
) -> None:
    """Raise :class:`HookFunctionNameError` when the configuration a save would
    create ``profile`` with names any function the pipeline could not invoke.

    Every reference is checked, including one copied unchanged from another
    profile, and the message says so and names the profile it came from (see
    :func:`new_profile_hook_function_name_problems`), since the setting may be
    one the caller did not touch.
    """
    problems = new_profile_hook_function_name_problems(after, sources)
    if problems:
        raise HookFunctionNameError(
            f"Configuration Profile '{profile}' was not created. A new profile is "
            "checked for every Lambda function it names, including settings "
            "copied unchanged from another profile, and the pipeline may invoke "
            "only functions whose name starts with 'GENAIIDP-'. Correct these "
            "settings before saving: " + "; ".join(problems)
        )
