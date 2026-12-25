# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Shrinks a template to what one set of parameters deploys.

The emulator refuses a template of more than :data:`MAX_NODES` parsed nodes, and the
root template has more. CloudFormation evaluates conditions before it creates anything,
so a template with its conditions already resolved for the run's parameters deploys the
same resources. :func:`resolve` does that, and drops ``Metadata``, which creates
nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: ``MAX_TEMPLATE_NODES`` in the emulator's CloudFormation service.
MAX_NODES = 20_000
_NO_VALUE = {"Ref": "AWS::NoValue"}


def count_nodes(value: Any) -> int:
    if isinstance(value, dict):
        return 1 + sum(count_nodes(item) for item in value.values())
    if isinstance(value, list):
        return 1 + sum(count_nodes(item) for item in value)
    return 1


class _Conditions:
    def __init__(self, template: Mapping[str, Any], values: Mapping[str, Any]) -> None:
        self._conditions = template.get("Conditions") or {}
        self._values = dict(values)
        for name, body in (template.get("Parameters") or {}).items():
            value = values.get(name, body.get("Default"))
            if value is not None:
                is_list = "List" in body["Type"]
                self._values[name] = str(value).split(",") if is_list else str(value)
        self._known: dict[str, bool] = {}

    def holds(self, name: str) -> bool:
        if name not in self._known:
            self._known[name] = bool(self._value(self._conditions[name]))
        return self._known[name]

    def _value(self, expression: Any) -> Any:
        if not isinstance(expression, dict):
            return expression
        ((function, argument),) = expression.items()
        if function == "Ref":
            return self._values[argument]
        if function == "Condition":
            return self.holds(argument)
        if function == "Fn::Equals":
            left, right = (self._value(item) for item in argument)
            return str(left) == str(right)
        if function == "Fn::Not":
            return not self._value(argument[0])
        if function == "Fn::And":
            return all([self._value(item) for item in argument])
        if function == "Fn::Or":
            return any([self._value(item) for item in argument])
        if function == "Fn::Join":
            return argument[0].join(self._value(argument[1]))
        raise ValueError(
            f"a condition uses {function}, which this module does not read"
        )


def _choose(value: Any, conditions: _Conditions) -> Any:
    """``value`` with every ``Fn::If`` replaced by the branch it selects."""
    if isinstance(value, dict):
        if len(value) == 1 and "Fn::If" in value:
            name, yes, no = value["Fn::If"]
            return _choose(yes if conditions.holds(name) else no, conditions)
        chosen = {key: _choose(item, conditions) for key, item in value.items()}
        return {key: item for key, item in chosen.items() if item != _NO_VALUE}
    if isinstance(value, list):
        chosen_items = [_choose(item, conditions) for item in value]
        return [item for item in chosen_items if item != _NO_VALUE]
    return value


def resolve(template: dict[str, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """``template`` as ``values`` deploy it.

    ``values`` holds the parameters given to the stack and the pseudo parameters a
    condition reads (``AWS::Region``, ``AWS::Partition``). A parameter it leaves out
    takes its default.
    """
    conditions = _Conditions(template, values)

    def deployed(section: str) -> dict[str, Any]:
        return {
            name: _choose(
                {key: item for key, item in body.items() if key != "Metadata"},
                conditions,
            )
            for name, body in (template.get(section) or {}).items()
            if "Condition" not in body or conditions.holds(body["Condition"])
        }

    resources = deployed("Resources")
    for body in resources.values():
        needs = body.get("DependsOn")
        if isinstance(needs, str):
            needs = [needs]
        if needs:
            body["DependsOn"] = [name for name in needs if name in resources]
    kept = {key: item for key, item in template.items() if key != "Metadata"}
    return {**kept, "Resources": resources, "Outputs": deployed("Outputs")}
