"""Prepare a feature-platform extension template for translation (``--extension``).

An extension template reads every value of its host through a pair,
``!If [HostValuesFromSsm, '{{resolve:ssm:/idp/<host>/<Name>}}', ImportValue]``,
chosen by its ``HostValueSource`` parameter (``exports`` or ``ssm``; see
``docs/feature-platform-developer-guide.md``). A Terraform module of an extension
installs on a host that publishes the Parameter Store values, and a Terraform host
has no exports at all, so the parameter is fixed to ``ssm`` before translation:

* the parameter is removed and every ``Ref`` to it becomes ``"ssm"``;
* every condition whose value is then known (``HostValuesFromSsm`` and any
  condition built only from known ones) is folded: an ``Fn::If`` on it is replaced
  by the branch it selects, a resource or output under it is kept without the
  condition or dropped, and the condition itself is removed;
* an ``Fn::ImportValue`` left anywhere afterwards refuses the translation, naming
  the resource, because an export is something no Terraform host has.

The ``{{resolve:ssm:...}}`` references that remain become ``aws_ssm_parameter``
data sources in the translator itself (``Translator.ssm_parameter``).

The extension's upgrade neutraliser is left out, as the host's is
(``expand.CLOUDFORMATION_UPDATE_RESOURCES``): it stops the Deletes a CloudFormation
update sends a renamed custom resource's old handler, and Terraform sends none. An
extension's neutraliser also has a role of its own, which goes with it, and every
``DependsOn`` naming a resource left out is dropped.

Nothing here is best-effort. A template that is not an extension of the host-value
contract is refused with :class:`ExtensionError`.
"""

from __future__ import annotations

import copy
from typing import Any

from .expand import CLOUDFORMATION_UPDATE_RESOURCES

#: The extension contract's names (``idp_feature_sdk.host_values``: SOURCE_PARAMETER,
#: SOURCE_SSM and CONDITION). Restated rather than imported, because the translator
#: does not depend on the feature SDK; ``tests/test_extension.py`` checks they agree.
SOURCE_PARAMETER = "HostValueSource"
SOURCE_SSM = "ssm"
CONDITION = "HostValuesFromSsm"

#: Resources of an extension template that exist for CloudFormation's update alone:
#: the host's three, plus the role an extension's neutraliser function has (the
#: host's neutraliser runs under a role declared elsewhere in the root template).
EXTENSION_UPDATE_RESOURCES = (
    *CLOUDFORMATION_UPDATE_RESOURCES,
    "UpgradeNeutraliserRole",
)


class ExtensionError(ValueError):
    """The template cannot be translated as an extension."""


_UNKNOWN = object()


def _replace_refs(value: Any, name: str, literal: str) -> Any:
    if isinstance(value, dict):
        if value == {"Ref": name}:
            return literal
        return {k: _replace_refs(v, name, literal) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_refs(v, name, literal) for v in value]
    return value


def _literal(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool)) and value is not None


def _text(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def _evaluate(node: Any, known: dict[str, bool]) -> Any:
    """``True``/``False`` when ``node`` (a condition expression) is decided by
    literals and conditions in ``known`` alone, else ``_UNKNOWN``."""
    if not isinstance(node, dict) or len(node) != 1:
        return _UNKNOWN
    fn, arg = next(iter(node.items()))
    if fn == "Condition":
        return known.get(arg, _UNKNOWN)
    if fn == "Fn::Equals" and isinstance(arg, list) and len(arg) == 2:
        a, b = arg
        if _literal(a) and _literal(b):
            return _text(a) == _text(b)
        return _UNKNOWN
    if fn == "Fn::Not" and isinstance(arg, list) and len(arg) == 1:
        inner = _evaluate(arg[0], known)
        return _UNKNOWN if inner is _UNKNOWN else not inner
    if fn in ("Fn::And", "Fn::Or") and isinstance(arg, list):
        values = [_evaluate(x, known) for x in arg]
        if fn == "Fn::And":
            if any(v is False for v in values):
                return False
            return True if all(v is True for v in values) else _UNKNOWN
        if any(v is True for v in values):
            return True
        return False if all(v is False for v in values) else _UNKNOWN
    return _UNKNOWN


#: A condition expression that is constantly true or false, for a known condition
#: still named by one that is not. The translator renders an ``Fn::Equals`` of two
#: literals as a constant.
_CONSTANT = {
    True: {"Fn::Equals": ["true", "true"]},
    False: {"Fn::Equals": ["true", "false"]},
}


def _inline_known(node: Any, known: dict[str, bool]) -> Any:
    if isinstance(node, dict):
        if set(node) == {"Condition"} and node["Condition"] in known:
            return _CONSTANT[known[node["Condition"]]]
        return {k: _inline_known(v, known) for k, v in node.items()}
    if isinstance(node, list):
        return [_inline_known(v, known) for v in node]
    return node


def _fold_ifs(value: Any, known: dict[str, bool]) -> Any:
    if isinstance(value, dict):
        if set(value) == {"Fn::If"} and isinstance(value["Fn::If"], list):
            args = value["Fn::If"]
            if len(args) == 3 and args[0] in known:
                chosen = args[1] if known[args[0]] else args[2]
                return _fold_ifs(chosen, known)
        return {k: _fold_ifs(v, known) for k, v in value.items()}
    if isinstance(value, list):
        return [_fold_ifs(v, known) for v in value]
    return value


def _import_values(value: Any, path: str) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        if "Fn::ImportValue" in value:
            found.append(path)
        for k, v in value.items():
            found.extend(_import_values(v, f"{path}.{k}"))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            found.extend(_import_values(v, f"{path}[{i}]"))
    return found


def _check_contract(template: dict[str, Any]) -> None:
    parameters = template.get("Parameters") or {}
    parameter = parameters.get(SOURCE_PARAMETER)
    if not isinstance(parameter, dict):
        raise ExtensionError(
            f"the template declares no {SOURCE_PARAMETER} parameter, so it reads its "
            "host's values from CloudFormation exports only, which a Terraform host "
            "does not have. Read them through the host-value pair (see "
            "docs/feature-platform-developer-guide.md) and publish again"
        )
    allowed = parameter.get("AllowedValues")
    if not isinstance(allowed, list) or SOURCE_SSM not in allowed:
        raise ExtensionError(
            f"{SOURCE_PARAMETER} does not allow {SOURCE_SSM!r} (AllowedValues "
            f"{allowed!r}), so the template cannot read the Parameter Store values"
        )


def prepare(template: dict[str, Any]) -> dict[str, Any]:
    """The extension template with ``HostValueSource`` fixed to ``ssm`` and the
    CloudFormation-update resources left out (module docstring)."""
    _check_contract(template)
    out = copy.deepcopy(template)
    del out["Parameters"][SOURCE_PARAMETER]
    out = _replace_refs(out, SOURCE_PARAMETER, SOURCE_SSM)

    conditions: dict[str, Any] = dict(out.get("Conditions") or {})
    known: dict[str, bool] = {}
    changed = True
    while changed:
        changed = False
        for name, expr in conditions.items():
            if name in known:
                continue
            value = _evaluate(expr, known)
            if value is not _UNKNOWN:
                known[name] = bool(value)
                changed = True
    if known.get(CONDITION) is not True:
        raise ExtensionError(
            f"the condition {CONDITION} does not evaluate to true with "
            f"{SOURCE_PARAMETER}={SOURCE_SSM}; it must be "
            f"!Equals [!Ref {SOURCE_PARAMETER}, {SOURCE_SSM}]"
        )
    remaining = {
        name: _inline_known(expr, known)
        for name, expr in conditions.items()
        if name not in known
    }
    if remaining:
        out["Conditions"] = remaining
    else:
        out.pop("Conditions", None)

    # The neutraliser may already be gone: load_template leaves the host's three out.
    dropped: set[str] = set(EXTENSION_UPDATE_RESOURCES)
    resources: dict[str, Any] = {}
    for lid, res in (out.get("Resources") or {}).items():
        if lid in EXTENSION_UPDATE_RESOURCES:
            dropped.add(lid)
            continue
        cond = res.get("Condition") if isinstance(res, dict) else None
        if cond in known:
            if not known[cond]:
                dropped.add(lid)
                continue
            res = {k: v for k, v in res.items() if k != "Condition"}
        resources[lid] = _fold_ifs(res, known)
    for lid, res in resources.items():
        deps = res.get("DependsOn")
        if deps is None:
            continue
        listed = [deps] if isinstance(deps, str) else list(deps)
        kept = [d for d in listed if d not in dropped]
        if not kept:
            res.pop("DependsOn")
        elif len(kept) != len(listed):
            res["DependsOn"] = kept
    out["Resources"] = resources
    if "Globals" in out:
        out["Globals"] = _fold_ifs(out["Globals"], known)

    outputs: dict[str, Any] = {}
    for name, output in (out.get("Outputs") or {}).items():
        cond = output.get("Condition") if isinstance(output, dict) else None
        if cond in known:
            if not known[cond]:
                continue
            output = {k: v for k, v in output.items() if k != "Condition"}
        outputs[name] = _fold_ifs(output, known)
    if "Outputs" in out:
        out["Outputs"] = outputs

    leftovers = [
        found
        for section in ("Globals", "Resources", "Outputs")
        for found in _import_values(out.get(section), section)
    ]
    if leftovers:
        raise ExtensionError(
            "Fn::ImportValue outside the host-value pair, at "
            + ", ".join(leftovers)
            + ": a Terraform host has no CloudFormation exports. Read the value "
            f"through !If [{CONDITION}, '{{{{resolve:ssm:/idp/${{MainStackName}}/"
            "<Name>}}', ...]"
        )
    return out
