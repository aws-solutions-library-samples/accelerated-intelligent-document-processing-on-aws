"""Fix a template parameter to a literal and fold the conditions it decides.

Two callers fix a parameter before translation: ``extension.prepare`` fixes an
extension's ``HostValueSource`` to ``ssm``, and ``expand.load_template`` fixes
each of ``expand.TERRAFORM_FIXED_PARAMETERS`` in any template that declares it.
Both remove the parameter, replace every ``Ref`` to it with the literal
(:func:`replace_refs`), then decide every condition the literals now settle
(:func:`known_conditions`) and fold them out of the template
(:func:`apply_known`):

* an ``Fn::If`` on a known condition is replaced by the branch it selects;
* a resource or output under a known condition is kept without the condition, or
  dropped when the condition is false, and every ``DependsOn`` naming a dropped
  resource loses that entry;
* a known condition is removed, and a remaining condition that names one gets a
  constant expression in its place.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

UNKNOWN = object()


def replace_refs(value: Any, name: str, literal: str) -> Any:
    """``value`` with every ``{"Ref": name}`` replaced by ``literal``."""
    if isinstance(value, dict):
        if value == {"Ref": name}:
            return literal
        return {k: replace_refs(v, name, literal) for k, v in value.items()}
    if isinstance(value, list):
        return [replace_refs(v, name, literal) for v in value]
    return value


def replace_in_subs(value: Any, name: str, literal: str) -> Any:
    """``value`` with every ``${name}`` in an ``Fn::Sub`` string replaced by
    ``literal``. A ``${!name}`` is CloudFormation's escape for the text itself and
    is left alone, and so is a ``${name}`` an ``Fn::Sub``'s own variable map
    defines, because that one names the variable and not the parameter."""
    pattern = re.compile(r"\$\{" + re.escape(name) + r"\}")
    escaped = literal.replace("${", "${!")

    def walk(v: Any) -> Any:
        if isinstance(v, dict):
            if set(v) == {"Fn::Sub"}:
                arg = v["Fn::Sub"]
                if isinstance(arg, str):
                    return {"Fn::Sub": pattern.sub(lambda _: escaped, arg)}
                if isinstance(arg, list) and len(arg) == 2 and isinstance(arg[0], str):
                    text, variables = arg
                    if not (isinstance(variables, dict) and name in variables):
                        text = pattern.sub(lambda _: escaped, text)
                    return {"Fn::Sub": [text, walk(variables)]}
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, list):
            return [walk(x) for x in v]
        return v

    return walk(value)


def _literal(value: Any) -> bool:
    return isinstance(value, (str, int, float, bool)) and value is not None


def _text(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def evaluate(node: Any, known: dict[str, bool]) -> Any:
    """``True``/``False`` when ``node`` (a condition expression) is decided by
    literals and conditions in ``known`` alone, else :data:`UNKNOWN`."""
    if not isinstance(node, dict) or len(node) != 1:
        return UNKNOWN
    fn, arg = next(iter(node.items()))
    if fn == "Condition":
        return known.get(arg, UNKNOWN)
    if fn == "Fn::Equals" and isinstance(arg, list) and len(arg) == 2:
        a, b = arg
        if _literal(a) and _literal(b):
            return _text(a) == _text(b)
        return UNKNOWN
    if fn == "Fn::Not" and isinstance(arg, list) and len(arg) == 1:
        inner = evaluate(arg[0], known)
        return UNKNOWN if inner is UNKNOWN else not inner
    if fn in ("Fn::And", "Fn::Or") and isinstance(arg, list):
        values = [evaluate(x, known) for x in arg]
        if fn == "Fn::And":
            if any(v is False for v in values):
                return False
            return True if all(v is True for v in values) else UNKNOWN
        if any(v is True for v in values):
            return True
        return False if all(v is False for v in values) else UNKNOWN
    return UNKNOWN


def known_conditions(conditions: dict[str, Any]) -> dict[str, bool]:
    """Every condition decided by literals alone, or by conditions that are."""
    known: dict[str, bool] = {}
    changed = True
    while changed:
        changed = False
        for name, expr in conditions.items():
            if name in known:
                continue
            value = evaluate(expr, known)
            if value is not UNKNOWN:
                known[name] = bool(value)
                changed = True
    return known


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


def fold_ifs(value: Any, known: dict[str, bool]) -> Any:
    """``value`` with every ``Fn::If`` on a known condition replaced by the branch
    it selects."""
    if isinstance(value, dict):
        if set(value) == {"Fn::If"} and isinstance(value["Fn::If"], list):
            args = value["Fn::If"]
            if len(args) == 3 and args[0] in known:
                chosen = args[1] if known[args[0]] else args[2]
                return fold_ifs(chosen, known)
        return {k: fold_ifs(v, known) for k, v in value.items()}
    if isinstance(value, list):
        return [fold_ifs(v, known) for v in value]
    return value


def apply_known(
    out: dict[str, Any], known: dict[str, bool], drop: Iterable[str] = ()
) -> None:
    """Fold the conditions in ``known`` out of ``out``, in place (module
    docstring). ``drop`` names resources to leave out whatever their condition;
    a ``DependsOn`` on one of them is dropped too."""
    drop = tuple(drop)
    conditions: dict[str, Any] = dict(out.get("Conditions") or {})
    remaining = {
        name: _inline_known(expr, known)
        for name, expr in conditions.items()
        if name not in known
    }
    if remaining:
        out["Conditions"] = remaining
    else:
        out.pop("Conditions", None)

    dropped: set[str] = set(drop)
    resources: dict[str, Any] = {}
    for lid, res in (out.get("Resources") or {}).items():
        if lid in drop:
            continue
        cond = res.get("Condition") if isinstance(res, dict) else None
        if cond in known:
            if not known[cond]:
                dropped.add(lid)
                continue
            res = {k: v for k, v in res.items() if k != "Condition"}
        resources[lid] = fold_ifs(res, known)
    for res in resources.values():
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
        out["Globals"] = fold_ifs(out["Globals"], known)

    outputs: dict[str, Any] = {}
    for name, output in (out.get("Outputs") or {}).items():
        cond = output.get("Condition") if isinstance(output, dict) else None
        if cond in known:
            if not known[cond]:
                continue
            output = {k: v for k, v in output.items() if k != "Condition"}
        outputs[name] = fold_ifs(output, known)
    if "Outputs" in out:
        out["Outputs"] = outputs
