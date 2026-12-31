# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``kie`` engine: Apache KIE Drools DMN, run in the workflows stack's engine Lambda.

Where ``builtin`` evaluates one FIRST-policy table over S-FEEL unary tests, ``kie`` evaluates
whole DMN models: every hit policy, full FEEL (arithmetic, dates, functions, contexts),
literal expressions, business knowledge models and decision requirement graphs. Numbers are
exact decimals end to end: ``Decimal`` here, FEEL's decimal on the engine side, and plain
decimal text on the wire between them, never a binary float.

Two entry points:

* ``KieEngine.evaluate(table, context)`` implements the ``Engine`` protocol, so a
  ``DecisionTable`` can name ``engine="kie"`` and be evaluated by ``decision_tables.evaluate``
  like any other table.
* ``KieEngine.evaluate_model(models, context, …)`` evaluates DMN XML directly and returns
  every decision's result and the engine's trace; workflow decision steps use this.

The engine is a Lambda function named by ``IDP_DMN_ENGINE_FUNCTION``. A caller that invokes
it some other way (tests, a local engine) passes ``invoke``. The engine refuses a model that
names code; that refusal arrives here as ``EngineRefusal``.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional
from xml.etree import ElementTree as ET

from ..stack_traces import lambda_error_summary
from .models import DecisionResult, DecisionTable, DecisionTableError

KIE = "kie"
ENGINE_FUNCTION_ENV = "IDP_DMN_ENGINE_FUNCTION"

Invoker = Callable[[dict[str, Any]], dict[str, Any]]


class EngineRefusal(DecisionTableError):
    """The engine refused the models or the request. ``code`` and ``findings`` say why."""

    def __init__(
        self, code: str, message: str, findings: Optional[list[dict]] = None
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.findings = findings or []


@dataclass
class DecisionOutput:
    """One decision's result as the engine reported it."""

    id: str
    name: str
    #: ``SUCCEEDED``, ``FAILED``, ``SKIPPED`` or ``NOT_EVALUATED``.
    status: str
    result: Any
    messages: list[dict] = field(default_factory=list)


@dataclass
class ModelEvaluation:
    """Every decision evaluated, the trace, and the model that was evaluated."""

    decisions: dict[str, DecisionOutput]
    trace: list[dict]
    messages: list[dict]
    model: dict

    def matched_rules(self, decision: str) -> list[str]:
        """Rule ids matched by the decision tables under ``decision``."""
        return [
            rule
            for event in self.trace
            if event.get("kind") == "decision_table" and event.get("node") == decision
            for rule in event.get("matchedRules", [])
        ]


def dumps_exact(value: Any) -> str:
    """JSON text with every ``Decimal`` written as a plain JSON number, never a float."""
    token = uuid.uuid4().hex
    decimals: dict[str, str] = {}

    def mark(item: Any) -> Any:
        if isinstance(item, Decimal):
            if not item.is_finite():
                raise ValueError(f"{item} is not a JSON number")
            key = f"{token}{len(decimals)}"
            decimals[key] = format(item, "f")
            return key
        if isinstance(item, float):
            raise TypeError(
                f"float {item!r} in a decision context: pass Decimal so the amount is exact"
            )
        if isinstance(item, Mapping):
            return {str(k): mark(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [mark(v) for v in item]
        return item

    text = json.dumps(mark(value), ensure_ascii=False)
    for key, number in decimals.items():
        text = text.replace(f'"{key}"', number)
    return text


def loads_exact(text: str | bytes) -> Any:
    """JSON with every number read as ``Decimal``: FEEL has one number type, and the
    engine writes an integral decimal (486.00 is 486 in FEEL) without a point."""
    return json.loads(text, parse_float=Decimal, parse_int=Decimal)


def _lambda_invoker(function_name: str) -> Invoker:
    import boto3

    client = boto3.client("lambda")

    def invoke(request: dict[str, Any]) -> dict[str, Any]:
        response = client.invoke(
            FunctionName=function_name,
            InvocationType="RequestResponse",
            Payload=dumps_exact(request).encode("utf-8"),
        )
        payload = response["Payload"].read()
        if response.get("FunctionError"):
            # The engine's error type and message, not its stack trace: the
            # refusal is returned by the workflow API and recorded on a case.
            raise EngineRefusal("ENGINE_ERROR", lambda_error_summary(payload)[:2000])
        return loads_exact(payload)

    return invoke


class KieEngine:
    """Evaluates through the KIE DMN engine Lambda."""

    def __init__(
        self, invoke: Optional[Invoker] = None, function_name: str = ""
    ) -> None:
        self._invoke = invoke
        self._function_name = function_name

    def _invoker(self) -> Invoker:
        if self._invoke is None:
            name = self._function_name or os.environ.get(ENGINE_FUNCTION_ENV, "")
            if not name:
                raise DecisionTableError(
                    f"the kie engine needs {ENGINE_FUNCTION_ENV} to name the engine function"
                )
            self._invoke = _lambda_invoker(name)
        return self._invoke

    def _call(self, request: dict[str, Any]) -> dict[str, Any]:
        response = self._invoker()(request)
        if not response.get("ok"):
            error = response.get("error") or {}
            raise EngineRefusal(
                error.get("code", "ENGINE_ERROR"),
                error.get("message", "the engine returned no result"),
                error.get("findings"),
            )
        return response

    def validate(self, models: Mapping[str, str]) -> list[dict]:
        """Compile the models; returns each model's decisions and inputs. Raises on refusal."""
        response = self._call({"action": "validate", "models": _models(models)})
        return response.get("models", [])

    def evaluate_model(
        self,
        models: Mapping[str, str],
        context: Mapping[str, Any],
        *,
        decisions: Optional[list[str]] = None,
        namespace: str = "",
        model_name: str = "",
    ) -> ModelEvaluation:
        """Evaluate decisions of one model (the first, unless named) against ``context``."""
        response = self._call(
            {
                "action": "evaluate",
                "models": _models(models),
                "namespace": namespace,
                "modelName": model_name,
                "decisions": list(decisions or []),
                "context": dict(context),
            }
        )
        outputs = {
            item["name"]: DecisionOutput(
                id=item.get("id", ""),
                name=item["name"],
                status=item.get("status", ""),
                result=item.get("result"),
                messages=item.get("messages", []),
            )
            for item in response.get("decisions", [])
        }
        return ModelEvaluation(
            decisions=outputs,
            trace=response.get("trace", []),
            messages=response.get("messages", []),
            model=response.get("model", {}),
        )

    def evaluate(
        self, table: DecisionTable, context: Mapping[str, Any]
    ) -> DecisionResult:
        """The ``Engine`` protocol: one table, any hit policy, through the engine Lambda."""
        xml, names = table_model(table)
        values = {
            column.expression: context.get(column.expression) for column in table.inputs
        }
        evaluation = self.evaluate_model(
            {table.id: xml},
            {
                names[column.expression]: values[column.expression]
                for column in table.inputs
            },
            decisions=[table.name or table.id],
        )
        decision = evaluation.decisions.get(table.name or table.id)
        if decision is None or decision.status != "SUCCEEDED":
            messages = "; ".join(
                m.get("text", "") for m in (decision.messages if decision else [])
            )
            raise DecisionTableError(f"table {table.id!r} did not evaluate: {messages}")
        result = decision.result
        if len(table.outputs) == 1:
            outputs = {table.outputs[0].name: result}
        elif isinstance(result, dict):
            outputs = {output.name: result.get(output.name) for output in table.outputs}
        else:
            # A multi-output COLLECT/RULE ORDER result is a list of rows.
            outputs = {"rows": result}
        matched = evaluation.matched_rules(table.name or table.id)
        return DecisionResult(
            matched_rule_id=matched[0] if len(matched) == 1 else "",
            default_used=not matched,
            outputs=outputs,
            inputs_used=values,
        )


def _models(models: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"name": name, "xml": xml} for name, xml in models.items()]


_DMN = "https://www.omg.org/spec/DMN/20230324/MODEL/"


def table_model(table: DecisionTable) -> tuple[str, dict[str, str]]:
    """A ``DecisionTable`` as a DMN model KIE compiles: one input data element per column.

    The builtin engine reads an input's ``expression`` as a context key (it may contain
    dots), which is not a FEEL name; here each distinct expression becomes an input data
    element ``in_<n>`` and the column reads that. Returns the XML and expression → name.
    """
    from .dmn import write_decision_table

    for column in table.inputs:
        if column.quantifier:
            raise DecisionTableError(
                f"input {column.id!r} uses quantifier {column.quantifier!r}, which is a "
                "builtin-engine extension; in FEEL write the test over the list instead"
            )
    names: dict[str, str] = {}
    for column in table.inputs:
        names.setdefault(column.expression, f"in_{len(names) + 1}")
    renamed = table.model_copy(deep=True)
    for column in renamed.inputs:
        column.expression = names[column.expression]
    xml = write_decision_table(renamed, dmn_version="1.5")

    ET.register_namespace("", _DMN)
    root = ET.fromstring(xml)
    decision = root.find(f"{{{_DMN}}}decision")
    if decision is None:
        raise DecisionTableError("the written table has no decision element")
    for index, (expression, name) in enumerate(names.items()):
        type_ref = next(c.type_ref for c in table.inputs if c.expression == expression)
        element = ET.Element(
            f"{{{_DMN}}}inputData", {"id": f"{table.id}_{name}", "name": name}
        )
        variable = ET.SubElement(
            element, f"{{{_DMN}}}variable", {"id": f"{table.id}_{name}_v", "name": name}
        )
        if type_ref:
            variable.set("typeRef", type_ref)
        root.insert(index, element)
        requirement = ET.Element(
            f"{{{_DMN}}}informationRequirement", {"id": f"{table.id}_{name}_req"}
        )
        ET.SubElement(
            requirement, f"{{{_DMN}}}requiredInput", {"href": f"#{table.id}_{name}"}
        )
        decision.insert(index, requirement)
    return ET.tostring(root, encoding="unicode"), names
