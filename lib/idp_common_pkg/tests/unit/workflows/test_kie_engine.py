# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``kie`` engine behind the ``Engine`` protocol, and its registration."""

import io
import json
from unittest.mock import MagicMock, patch

import pytest
from defusedxml import ElementTree as SafeET

from idp_common.decision_tables import ENGINES, DecisionTable
from idp_common.decision_tables.kie import (
    EngineRefusal,
    KieEngine,
    _lambda_invoker,
    table_model,
)
from idp_common.decision_tables.models import (
    DecisionTableError,
    TableInput,
    TableOutput,
    TableRule,
)

from .conftest import RecordedEngine

pytestmark = pytest.mark.unit

DMN = "{https://www.omg.org/spec/DMN/20230324/MODEL/}"


def _table(**overrides):
    fields = dict(
        id="route",
        name="Route",
        hit_policy="UNIQUE",
        inputs=[TableInput(id="i1", expression="extraction.total", type_ref="number")],
        outputs=[TableOutput(id="o1", name="queue", type_ref="string")],
        rules=[
            TableRule(id="big", input_entries=["> 1000"], output_entries=['"senior"']),
            TableRule(
                id="small", input_entries=["<= 1000"], output_entries=['"standard"']
            ),
        ],
    )
    fields.update(overrides)
    return DecisionTable(**fields)


def test_kie_is_registered_beside_builtin_and_loads_on_first_use(monkeypatch):
    assert set(ENGINES) == {"builtin", "kie"}
    calls = []

    class Stub:
        def evaluate(self, table, context):
            calls.append((table.id, dict(context)))
            return "answer"

    monkeypatch.setattr("idp_common.decision_tables.kie.KieEngine", lambda: Stub())
    lazy = type(ENGINES["kie"])()
    assert lazy.evaluate(_table(), {"extraction.total": 1}) == "answer"
    assert calls == [("route", {"extraction.total": 1})]


def test_a_table_becomes_a_model_with_one_input_data_per_expression():
    xml, names = table_model(_table())
    assert names == {"extraction.total": "in_1"}
    root = SafeET.fromstring(xml)
    inputs = root.findall(f"{DMN}inputData")
    assert [element.get("name") for element in inputs] == ["in_1"]
    assert (
        root.find(f"{DMN}decision/{DMN}informationRequirement/{DMN}requiredInput").get(
            "href"
        )
        == "#route_in_1"
    )
    assert root.find(f".//{DMN}inputExpression/{DMN}text").text == "in_1"


def test_evaluate_through_the_protocol_maps_the_engine_answer():
    engine = RecordedEngine(
        {
            "ok": True,
            "decisions": [
                {
                    "id": "route",
                    "name": "Route",
                    "status": "SUCCEEDED",
                    "result": "senior",
                }
            ],
            "trace": [
                {
                    "kind": "decision_table",
                    "node": "Route",
                    "matchedRules": ["big"],
                    "selectedRules": ["big"],
                }
            ],
            "messages": [],
        }
    )
    result = KieEngine(invoke=engine).evaluate(_table(), {"extraction.total": 1200})
    assert result.outputs == {"queue": "senior"}
    assert result.matched_rule_id == "big"
    assert not result.default_used
    assert result.inputs_used == {"extraction.total": 1200}
    request = engine.requests[0]
    assert request["context"] == {"in_1": 1200}
    assert request["decisions"] == ["Route"]


def test_a_refusal_raises_with_the_engine_code():
    engine = KieEngine(
        invoke=RecordedEngine(
            {
                "ok": False,
                "error": {
                    "code": "MODEL_REFUSED",
                    "message": "no",
                    "findings": [{"code": "DTD_REFUSED"}],
                },
            }
        )
    )
    with pytest.raises(EngineRefusal) as raised:
        engine.evaluate_model({"m": "<x/>"}, {})
    assert raised.value.code == "MODEL_REFUSED"
    assert raised.value.findings == [{"code": "DTD_REFUSED"}]


def test_the_builtin_quantifier_extension_is_refused():
    table = _table(inputs=[TableInput(id="i1", expression="tags", quantifier="any")])
    with pytest.raises(DecisionTableError, match="quantifier"):
        table_model(table)


def test_without_a_function_name_the_engine_says_what_is_missing(monkeypatch):
    monkeypatch.delenv("IDP_DMN_ENGINE_FUNCTION", raising=False)
    with pytest.raises(DecisionTableError, match="IDP_DMN_ENGINE_FUNCTION"):
        KieEngine().evaluate_model({"m": "<x/>"}, {})


def test_an_engine_function_error_is_refused_without_its_stack_trace():
    # The refusal reaches the workflow API's responses and a case's decision event.
    payload = json.dumps(
        {
            "errorMessage": "model has no decision named Route",
            "errorType": "java.lang.IllegalArgumentException",
            "stackTrace": ["org.example.dmn.Handler.handleRequest(Handler.java:88)"],
        }
    ).encode()
    client = MagicMock()
    client.invoke.return_value = {
        "FunctionError": "Unhandled",
        "Payload": io.BytesIO(payload),
    }
    with patch("boto3.client", return_value=client):
        invoke = _lambda_invoker("engine-fn")
    with pytest.raises(EngineRefusal) as raised:
        invoke({"op": "evaluate"})
    assert raised.value.code == "ENGINE_ERROR"
    assert "Handler.java" not in str(raised.value)
    assert str(raised.value) == (
        "ENGINE_ERROR: java.lang.IllegalArgumentException: "
        "model has no decision named Route"
    )
