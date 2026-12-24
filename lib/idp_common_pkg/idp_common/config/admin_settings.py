# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The settings of a configuration profile that only an Admin may change.

An Author may edit a profile's classes, prompts, models and processing options,
but some settings decide what the pipeline's own roles invoke or which safety
policy a document is held to, and those are Admin-only:

- the sections listed in :data:`ADMIN_ONLY_SECTIONS`, whole: the review routing
  rules and the human-review gate, the malware-scan policy, the hook-only model
  policy, the preprocessing and postprocessing hooks and value protection;
- every function or resource a step invokes, wherever it is declared: any field
  named ``arn`` or ``endpoint`` or ending in ``_arn`` (a LambdaHook model's
  ``model_lambda_hook_arn``, a decision model's ``endpoint``, a project ARN), and
  every step's ``postHook`` list, whole.

The second group is derived from the declared fields of :class:`IDPConfig`, so a
field added later with one of those names is covered without being listed here.
Only declared model fields are read: class schemas and other free-form dicts are
never searched, because their keys are names the user chose.

:func:`admin_only_setting_changes` compares two configurations and names what
differs; the API's write guard refuses a non-Admin save that changes any of it.
"""

from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional, Tuple

from pydantic import BaseModel

from .models import IDPConfig

#: Top-level sections an Admin alone may change, compared whole.
ADMIN_ONLY_SECTIONS: Tuple[str, ...] = (
    "routing",
    "hitl",
    "malware_scanning",
    "model_routing",
    "preprocessing",
    "postprocessing",
    "value_protection",
)

#: Field names, at any depth, that hold a step's hook registrations.
_HOOK_LIST_FIELDS = frozenset({"postHook"})


def names_an_invoked_target(field_name: str) -> bool:
    """Whether a declared field with this name names something a step invokes."""
    return (
        field_name in ("arn", "endpoint")
        or field_name.endswith("_arn")
        or field_name in _HOOK_LIST_FIELDS
    )


def _dump(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, list):
        return [_dump(item) for item in value]
    if isinstance(value, dict):
        return {key: _dump(item) for key, item in value.items()}
    return value


def _walk(value: Any, path: str) -> Iterator[Tuple[str, Any]]:
    """``(path, value)`` for every invoked-target field under ``value``.

    Recurses through models and through lists and dicts of models only.
    """
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            child = getattr(value, name, None)
            child_path = f"{path}.{name}" if path else name
            if names_an_invoked_target(name):
                yield child_path, _dump(child)
            else:
                yield from _walk(child, child_path)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            if isinstance(item, BaseModel):
                yield from _walk(item, f"{path}[{i}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, BaseModel):
                yield from _walk(item, f"{path}.{key}")


def admin_only_settings(config: Optional[IDPConfig]) -> Dict[str, Any]:
    """``{path: value}`` for every Admin-only setting of ``config``.

    ``None`` stands for a profile with nothing stored, which is compared as the
    built-in defaults.
    """
    if config is None:
        config = IDPConfig()
    settings: Dict[str, Any] = {}
    for section in ADMIN_ONLY_SECTIONS:
        settings[section] = _dump(getattr(config, section, None))
    for name in type(config).model_fields:
        if name in ADMIN_ONLY_SECTIONS:
            continue
        child = getattr(config, name, None)
        if names_an_invoked_target(name):
            settings[name] = _dump(child)
        else:
            settings.update(_walk(child, name))
    return settings


def admin_only_setting_changes(
    before: Optional[IDPConfig], after: IDPConfig
) -> List[str]:
    """The Admin-only settings that differ between ``before`` and ``after``.

    Paths are dotted (``extraction.confidence.decision_model.endpoint``), with a
    list index in brackets, sorted. ``before`` of ``None`` is the built-in
    defaults.
    """
    old = admin_only_settings(before)
    new = admin_only_settings(after)
    return sorted(
        path for path in old.keys() | new.keys() if old.get(path) != new.get(path)
    )
