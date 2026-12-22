# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What ``deploy`` and ``deploy-pack`` submit for the template's parameters.

Both commands take ``--parameters key=value,key2=value2``, exactly as
``idp-cli deploy`` does, read by the shared parser in
``idp_feature_sdk/parameters.py`` (a byte-identical copy of
``idp_cli/parameters.py``, compared by a test). This module holds what happens to
the values once parsed, so the commands only print what they are told:

* **Every key is checked against the template.** A key the template does not
  declare is refused before anything is submitted, with the keys it does take.
  ``idp-cli deploy`` submits such a key and CloudFormation refuses the whole stack
  operation; refusing first gives the same outcome with the list of valid keys,
  and the same check covers a Terraform module. ``deploy`` also refuses the keys
  it sets itself (``MainStackName``, ``FeatureBucket``, ``HostValueSource``),
  naming the option that sets each. A pack's ``AdminEmail`` and ``HostStackName``
  are not refused: as in ``idp-cli deploy``, a ``--parameters`` value wins over
  the command's own.
* **An update keeps what it is not told.** On an existing stack, every parameter
  the template declares that is not given is submitted with ``UsePreviousValue``:
  the rule ``idp-cli deploy`` applies to the main stack, the console applies to an
  update, and ``idp-cli upgrade reapply-extensions`` applies to an extension
  (``idp_sdk``'s ``host_value_drift``; a test compares the two). Without it
  CloudFormation gives each omitted parameter its template default, which is how
  an update reset an integration's endpoint parameters to empty. A parameter new
  in the template, with no previous value, takes its default. ``deploy-pack``
  alone also lets a value still at the old template's default follow a changed
  default (``previous_defaults`` in :func:`stack_parameters`), because a pack
  wrapper's publish-baked bucket, prefix and ``FeatureVersion`` are defaults that
  must move to the release being deployed.
* **A NoEcho value is never printed.** :func:`describe` writes ``(NoEcho, set)``
  for one, whatever the source of its value.

Nothing here calls AWS: the template's parameters come from the local template or
from ``ValidateTemplate``, the stack's current parameters from the
``DescribeStacks`` entry the caller already holds, and, for ``deploy-pack``, the
defaults of the template the stack runs from ``GetTemplateSummary``
(``pack.create_or_update_stack``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set

#: What :func:`describe` prints in place of a NoEcho value.
NO_ECHO_SHOWN = "(NoEcho, set)"
#: What :func:`describe` prints for a parameter kept at its previous value.
KEPT_SHOWN = "(previous value kept)"


class ParameterError(ValueError):
    """A ``--parameters`` key cannot be used (the message says why)."""


# ----------------------------------------------------------------- template
@dataclass(frozen=True)
class ParameterSpec:
    """What the installer needs to know of one template parameter."""

    no_echo: bool = False
    #: The default as CloudFormation text, ``None`` for a parameter without one.
    default: Optional[str] = None


def _default_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(str(v) for v in value)
    return str(value)


def template_parameters(template: Mapping[str, Any]) -> Dict[str, ParameterSpec]:
    """A parsed template's ``Parameters``, by name."""
    out: Dict[str, ParameterSpec] = {}
    for key, spec in (template.get("Parameters") or {}).items():
        spec = spec if isinstance(spec, dict) else {}
        out[str(key)] = ParameterSpec(
            no_echo=str(spec.get("NoEcho")).lower() == "true",
            default=_default_text(spec.get("Default")),
        )
    return out


def validated_parameters(
    validation: Mapping[str, Any],
) -> Dict[str, ParameterSpec]:
    """The parameters of a ``ValidateTemplate`` or ``GetTemplateSummary``
    response, by name."""
    return {
        p["ParameterKey"]: ParameterSpec(
            no_echo=bool(p.get("NoEcho")), default=p.get("DefaultValue")
        )
        for p in validation.get("Parameters") or []
        if "ParameterKey" in p
    }


def no_echo_keys(declared: Optional[Mapping[str, ParameterSpec]]) -> List[str]:
    return sorted(k for k, spec in (declared or {}).items() if spec.no_echo)


def check_requested(
    requested: Mapping[str, str],
    declared: Iterable[str],
    managed: Mapping[str, str],
) -> None:
    """Refuse a key the template does not declare, or one the installer sets.

    ``managed`` maps each key the installer sets to the option an operator uses
    for it (``MainStackName`` -> ``--host-stack-name``); it is refused whether or
    not the template declares it.
    """
    declared = set(declared)
    taken = sorted(k for k in requested if k in managed)
    if taken:
        raise ParameterError(
            "the installer sets "
            + ", ".join(f"{k} ({managed[k]})" for k in taken)
            + " itself; use that instead of --parameters"
        )
    unknown = sorted(k for k in requested if k not in declared)
    if unknown:
        valid = sorted(declared - set(managed))
        raise ParameterError(
            "the template declares no parameter "
            + ", ".join(unknown)
            + ". It takes: "
            + (", ".join(valid) if valid else "(none)")
        )


#: The feature-stack parameters ``idp-feature-cli deploy`` sets itself, with
#: what sets each.
FEATURE_MANAGED_PARAMETERS = {
    "MainStackName": "--host-stack-name",
    "FeatureBucket": "--bucket-basename, or the --template-url bucket",
    "HostValueSource": "chosen from the host by the installer",
}


def feature_parameters(
    requested: Mapping[str, str],
    flags: Mapping[str, Optional[str]],
    declared: Mapping[str, Any],
) -> Dict[str, str]:
    """The operator's values for a feature stack: each of the command's own
    options in ``flags`` (``--log-level`` -> ``LogLevel``, ...) that the template
    declares, then ``requested`` (``--parameters``), checked against ``declared``.

    A flag for a parameter the template lacks is left out, as it always was, so
    one command works across extension releases. A ``--parameters`` value for the
    same key as a flag wins, as it does in ``idp-cli deploy`` (whose
    ``build_parameters`` applies the additional parameters last)."""
    check_requested(requested, declared, FEATURE_MANAGED_PARAMETERS)
    out = {
        key: value
        for key, value in flags.items()
        if value is not None and key in declared
    }
    out.update(requested)
    return out


# ----------------------------------------------------------------- the call
def stack_parameters(
    given: Mapping[str, str],
    *,
    declared: Optional[Mapping[str, ParameterSpec]],
    current: Optional[Mapping[str, str]],
    previous_defaults: Optional[Mapping[str, Optional[str]]] = None,
) -> List[Dict[str, Any]]:
    """The ``Parameters`` of a CreateStack or UpdateStack.

    ``given`` are the values to submit (the installer's own and the operator's).
    ``current`` is the stack's parameters (key -> value, as ``DescribeStacks``
    reports them), ``None`` for a create. ``declared`` is the new template's
    parameters (``None`` when unknown), and ``previous_defaults`` the defaults of
    the template the stack runs now, passed only by ``deploy-pack``.

    On a create: each given value, and every other parameter at its default.

    On an update: each given value, and every other parameter the stack has at
    its previous value (``UsePreviousValue``), except a parameter the new template
    does not declare, which is left out as CloudFormation would refuse it.

    With ``previous_defaults``, also a parameter whose value is still the default
    of the template the stack runs, where the new template has a *different*
    default, is left out so that it takes the new one. That is what moves a pack
    wrapper's publish-baked bucket, prefix and ``FeatureVersion`` to the release
    being deployed. It cannot tell such a value from one an operator set to the
    same text, which is why ``deploy`` does not pass it. A NoEcho parameter is
    always kept, as ``DescribeStacks`` does not return its value to compare.

    A parameter new in the template, which the stack does not have, takes its
    default. Every given key is submitted: the caller decides what to give (the
    operator's keys are checked by :func:`check_requested` first, and a feature
    template's contract parameters are submitted unconditionally).
    """
    out: List[Dict[str, Any]] = [
        {"ParameterKey": key, "ParameterValue": value} for key, value in given.items()
    ]
    for key, value in (current or {}).items():
        if key in given or (declared is not None and key not in declared):
            continue
        if _follows_new_default(key, value, declared, previous_defaults):
            continue
        out.append({"ParameterKey": key, "UsePreviousValue": True})
    return out


def _follows_new_default(
    key: str,
    value: str,
    declared: Optional[Mapping[str, ParameterSpec]],
    previous_defaults: Optional[Mapping[str, Optional[str]]],
) -> bool:
    spec = (declared or {}).get(key)
    if spec is None or spec.no_echo or previous_defaults is None:
        return False
    old = previous_defaults.get(key)
    return (
        key in previous_defaults
        and old is not None
        and value == old
        and spec.default is not None
        and spec.default != old
    )


def current_parameters(stack: Optional[Mapping[str, Any]]) -> Optional[Dict[str, str]]:
    """A ``DescribeStacks`` entry's parameters (key -> value), ``None`` with no
    stack."""
    if stack is None:
        return None
    return {
        p["ParameterKey"]: str(p.get("ParameterValue", ""))
        for p in stack.get("Parameters") or []
        if "ParameterKey" in p
    }


def followed_defaults(
    parameters: Sequence[Mapping[str, Any]],
    current: Optional[Mapping[str, str]],
    declared: Optional[Mapping[str, ParameterSpec]],
) -> List[str]:
    """``Key = default`` lines for the current parameters an update leaves out
    so they take the new template's default (:func:`stack_parameters`)."""
    sent = {p["ParameterKey"] for p in parameters}
    lines = []
    for key in sorted(current or {}):
        spec = (declared or {}).get(key)
        if key not in sent and spec is not None:
            lines.append(f"{key} = {spec.default!r} (the new template's default)")
    return lines


def describe(
    parameters: Sequence[Mapping[str, Any]], no_echo: Iterable[str]
) -> List[str]:
    """``Key = value`` lines for the parameters of a stack operation, a NoEcho
    value replaced by :data:`NO_ECHO_SHOWN` and a kept one by
    :data:`KEPT_SHOWN`."""
    hidden: Set[str] = set(no_echo)
    lines = []
    for p in sorted(parameters, key=lambda p: p["ParameterKey"]):
        key = p["ParameterKey"]
        if p.get("UsePreviousValue"):
            shown = KEPT_SHOWN
        elif key in hidden:
            shown = NO_ECHO_SHOWN
        else:
            shown = repr(p.get("ParameterValue", ""))
        lines.append(f"{key} = {shown}")
    return lines
