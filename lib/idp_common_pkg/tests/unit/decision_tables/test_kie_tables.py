# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""How the ``kie`` engine writes a decision table, sends its context and reads the answer.

What the real engine answers for these models is tested against its recorded responses in
``tests/unit/review_queues/test_routing_kie_parity.py``. Here the client's own half is
pinned: the model's shape, the readings each value is sent as, and the errors.
"""

import io
import json
from decimal import Decimal

import pytest
from defusedxml import ElementTree as SafeET

from idp_common.decision_tables.kie import (
    CODE_EVALUATION_FAILED,
    CODE_INVOKE_FAILED,
    CODE_NOT_CONFIGURED,
    MODEL_DECISION,
    EngineRefusal,
    KieEngine,
    table_model,
)
from idp_common.decision_tables.models import (
    DecisionTable,
    DecisionTableError,
    EngineError,
    TableInput,
    TableOutput,
    TableRule,
    UnaryTestSyntaxError,
)
from idp_common.workflows.dmn_guard import model_identity

pytestmark = pytest.mark.unit

DMN = "{https://www.omg.org/spec/DMN/20230324/MODEL/}"


def _table(inputs, rules, outputs=None, **fields):
    return DecisionTable(
        id=fields.pop("id", "route-1"),
        name=fields.pop("name", "route-1"),
        hit_policy=fields.pop("hit_policy", "FIRST"),
        inputs=inputs,
        outputs=outputs or [TableOutput(id="o", name="queue", default='"none"')],
        rules=rules,
    )


def _rule(rule_id, *entries, output='"q"'):
    return TableRule(id=rule_id, input_entries=list(entries), output_entries=[output])


class TestTheModel:
    def test_a_decision_with_its_variable_and_one_input_data_per_expression(self):
        model = table_model(
            _table(
                [
                    TableInput(id="a", expression="field.total", type_ref="number"),
                    TableInput(id="b", expression="field.total", type_ref="number"),
                    TableInput(id="c", expression="tags", quantifier="any"),
                ],
                [_rule("1st rule", "> 1", "< 9", '"x"')],
            )
        )
        root = SafeET.fromstring(model.xml)
        decision = root.find(f"{DMN}decision")
        # KIE refuses a decision without a variable, and it must come first.
        assert decision[0].tag == f"{DMN}variable"
        assert (decision.get("id"), decision.get("name")) == (MODEL_DECISION,) * 2
        assert [e.get("name") for e in root.findall(f"{DMN}inputData")] == [
            "in_1",
            "in_2",
        ]
        assert [
            r.find(f"{DMN}requiredInput").get("href")
            for r in decision.findall(f"{DMN}informationRequirement")
        ] == ["#decision_in_1", "#decision_in_2"]
        assert model.names == {"field.total": "in_1", "tags": "in_2"}
        # Rules are numbered in the model and mapped back.
        assert [r.get("id") for r in root.iter(f"{DMN}rule")] == ["rule_1"]
        assert model.rule_id("rule_1") == "1st rule"
        assert model.rule_id("rule_2") == model.rule_id("other") == ""
        # An input is its readings, so it carries no FEEL type.
        assert not [e for e in root.iter(f"{DMN}inputExpression") if e.get("typeRef")]

    @pytest.mark.parametrize(
        "entry, quantifier, feel",
        [
            ("-", "", "-"),
            ("-", "all", "-"),
            ("> 1000", "", "(?.as_number > 1000) = true"),
            ('"PO-backed"', "", '(?.as_string = "PO-backed") = true'),
            ("false", "", "(?.as_boolean = false) = true"),
            ('!= "pass"', "", '(?.as_string != "pass") = true'),
            ("not(> 5)", "", "(not(?.as_number > 5)) = true"),
            ("null", "", "(?.is_null) = true"),
            ("[1..5)", "", "(?.as_number >= 1 and ?.as_number < 5) = true"),
            ('= date("2024-01-31")', "", '(?.as_date = "2024-01-31") = true'),
            # Booleans have no order; builtin reads the test as unknown.
            ("> false", "", "(null) = true"),
            (
                '"A", > 2',
                "any",
                "some item in ? satisfies "
                '(((item.as_string = "A") or (item.as_number > 2)) = true)',
            ),
            (
                '"A"',
                "all",
                "count(?) > 0 and (every item in ? satisfies "
                '((item.as_string = "A") = true))',
            ),
        ],
    )
    def test_each_entry_is_a_feel_test_over_the_readings(self, entry, quantifier, feel):
        column = TableInput(id="a", expression="x", quantifier=quantifier)
        model = table_model(_table([column], [_rule("r", entry)]))
        [cell] = SafeET.fromstring(model.xml).iter(f"{DMN}inputEntry")
        assert cell.find(f"{DMN}text").text == feel

    def test_the_same_table_is_the_same_model(self):
        """The engine caches compiled models by their text."""
        table = _table([TableInput(id="a", expression="x")], [_rule("r", "> 1")])
        assert table_model(table).xml == table_model(table.model_copy(deep=True)).xml

    @pytest.mark.parametrize(
        "change, error",
        [
            ({"quantifier": "most"}, DecisionTableError),
            ({"allowed_values": "> 0"}, DecisionTableError),
        ],
    )
    def test_what_the_translation_refuses(self, change, error):
        column = TableInput(id="a", expression="x", **change)
        with pytest.raises(error):
            table_model(_table([column], [_rule("r", "> 1")]))

    def test_a_rule_without_an_entry_per_input_is_refused(self):
        with pytest.raises(DecisionTableError, match="one entry per input"):
            table_model(_table([TableInput(id="a", expression="x")], [_rule("r")]))

    def test_a_cell_that_is_not_a_unary_test_is_refused(self):
        with pytest.raises(UnaryTestSyntaxError):
            table_model(
                _table([TableInput(id="a", expression="x")], [_rule("r", "x > 1")])
            )


class TestTheContext:
    def _input(self, *entries, quantifier=""):
        column = TableInput(id="a", expression="x", quantifier=quantifier)
        return table_model(
            _table([column], [_rule(f"r{i}", e) for i, e in enumerate(entries)])
        )

    def test_a_value_is_sent_as_the_readings_its_column_tests_use(self):
        model = self._input('"N/A"', "> 10", "null")
        assert model.context({"x": " 12 "}) == {
            "in_1": {"is_null": False, "as_number": Decimal("12"), "as_string": " 12 "}
        }
        assert model.context({}) == {
            "in_1": {"is_null": True, "as_number": None, "as_string": None}
        }

    @pytest.mark.parametrize(
        "value, number",
        [
            # A float as the decimal a document wrote, not its binary value.
            (0.1, Decimal("0.1")),
            (12000.1, Decimal("12000.1")),
            (1e16, Decimal("1E+16")),
            (7, Decimal(7)),
            (Decimal("1.50"), Decimal("1.50")),
            ("1_000.5", Decimal("1000.5")),
            # What builtin does not read as a number is not one here either.
            (True, None),
            ("1,000", None),
            (float("nan"), None),
            (float("inf"), None),
            ([1], None),
        ],
    )
    def test_a_number_is_an_exact_decimal(self, value, number):
        sent = self._input("> 1").context({"x": value})["in_1"]["as_number"]
        assert sent == number
        assert not isinstance(sent, float)

    def test_a_date_reading_is_iso_text(self):
        model = self._input('= date("2024-01-01")')
        sent = model.context({"x": "2024-01-01T23:00:00+01:00"})
        assert sent == {"in_1": {"as_date": "2024-01-01"}}

    def test_a_quantified_column_sends_a_list_of_readings(self):
        model = self._input('"A"', quantifier="any")
        assert model.context({"x": ["A", 3]}) == {
            "in_1": [{"as_string": "A"}, {"as_string": None}]
        }
        # A value that is not a list is a list of one, which builtin answers alike.
        assert model.context({"x": "A"}) == {"in_1": [{"as_string": "A"}]}
        assert model.context({}) == {"in_1": [{"as_string": None}]}


def _answer(result, matched=(), selected=None, status="SUCCEEDED"):
    selected = list(matched[:1]) if selected is None else selected
    return {
        "ok": True,
        "decisions": [
            {"id": "decision", "name": "decision", "status": status, "result": result}
        ],
        "trace": [
            {
                "kind": "decision_table",
                "node": "decision",
                "matchedRules": list(matched),
                "selectedRules": selected,
            }
        ],
        "messages": [],
    }


class _Engine:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


TABLE = _table(
    [TableInput(id="a", expression="total", type_ref="number")],
    [_rule("big", "> 1000", output='"senior"'), _rule("any", "-", output='"std"')],
)


class TestTheAnswer:
    def test_first_reports_the_selected_rule_when_several_match(self):
        engine = _Engine(_answer("senior", matched=["rule_1", "rule_2"]))
        result = KieEngine(invoke=engine).evaluate(TABLE, {"total": 1200.5})
        assert result.matched_rule_id == "big"
        assert not result.default_used
        assert result.outputs == {"queue": "senior"}
        assert result.inputs_used == {"total": 1200.5}
        [request] = engine.requests
        assert request["decisions"] == [MODEL_DECISION]
        assert request["context"] == {"in_1": {"as_number": Decimal("1200.5")}}

    def test_the_request_picks_the_table_s_model_whatever_its_id(self):
        """The model is keyed by the table's id and named by its ``definitions``
        element, and the engine selects by the latter: a request that names a model
        must name that one, and one that names none must hold it alone."""
        engine = _Engine(_answer("senior", matched=["rule_1"]))
        table = TABLE.model_copy(update={"id": "review-routing", "name": "Claims"})
        KieEngine(invoke=engine).evaluate(table, {"total": 1200.5})
        (request,) = engine.requests
        (model,) = request["models"]
        namespace, name = model_identity(model["xml"])
        assert model["name"] == "review-routing" != name
        assert request["modelName"] in ("", name)
        assert request["namespace"] in ("", namespace)

    def test_no_match_is_the_default(self):
        result = KieEngine(invoke=_Engine(_answer("none"))).evaluate(TABLE, {})
        assert (result.matched_rule_id, result.default_used) == ("", True)

    def test_a_multi_output_table_with_no_result_has_none_for_each_output(self):
        table = TABLE.model_copy(
            update={
                "outputs": [
                    TableOutput(id="o1", name="a"),
                    TableOutput(id="o2", name="b"),
                ],
                "rules": [
                    TableRule(
                        id="r", input_entries=["> 1"], output_entries=['"x"', '"y"']
                    )
                ],
            }
        )
        result = KieEngine(invoke=_Engine(_answer(None))).evaluate(table, {"total": 0})
        assert result.outputs == {"a": None, "b": None}


class TestWhenTheEngineCannotAnswer:
    def test_no_engine_function_is_not_configured(self, monkeypatch):
        monkeypatch.delenv("IDP_DMN_ENGINE_FUNCTION", raising=False)
        with pytest.raises(EngineError) as raised:
            KieEngine().evaluate(TABLE, {"total": 1})
        assert (raised.value.engine, raised.value.code) == ("kie", CODE_NOT_CONFIGURED)

    def test_a_failed_call_keeps_its_cause(self):
        cause = ConnectionError("no route to the engine")
        with pytest.raises(EngineError) as raised:
            KieEngine(invoke=_Engine(cause)).evaluate(TABLE, {"total": 1})
        assert raised.value.code == CODE_INVOKE_FAILED
        assert raised.value.__cause__ is cause

    def test_a_refusal_keeps_the_engine_s_code(self):
        refusal = {"ok": False, "error": {"code": "COMPILE_FAILED", "message": "no"}}
        with pytest.raises(EngineRefusal) as raised:
            KieEngine(invoke=_Engine(refusal)).evaluate(TABLE, {"total": 1})
        assert isinstance(raised.value, EngineError)
        assert (raised.value.engine, raised.value.code) == ("kie", "COMPILE_FAILED")

    def test_a_decision_that_did_not_evaluate(self):
        answer = _answer(None, status="FAILED")
        with pytest.raises(EngineError) as raised:
            KieEngine(invoke=_Engine(answer)).evaluate(TABLE, {"total": 1})
        assert raised.value.code == CODE_EVALUATION_FAILED

    def test_a_failed_call_can_be_tried_again(self):
        """The call did not reach the engine: the same call can succeed in a moment,
        and the shared transient classifier reads the same verdict."""
        from idp_common.utils.transient_errors import is_transient_error

        with pytest.raises(EngineError) as raised:
            KieEngine(invoke=_Engine(ConnectionError("no route"))).evaluate(
                TABLE, {"total": 1}
            )
        assert raised.value.retry_later is True
        assert is_transient_error(raised.value)

    @pytest.mark.parametrize(
        "code, later",
        [
            ("TooManyRequestsException", True),
            ("ThrottlingException", True),
            ("ServiceException", True),
            ("503", True),
            # The engine's alias, while a stack update is still creating it.
            ("ResourceNotFoundException", True),
            ("ResourceConflictException", True),
            ("SnapStartNotReadyException", True),
            ("AccessDeniedException", False),
            ("KMSAccessDeniedException", False),
            ("KMSDisabledException", False),
            ("KMSNotFoundException", False),
            ("InvalidParameterValueException", False),
            ("RequestTooLargeException", False),
            ("InvalidRuntimeException", False),
            ("SnapStartException", False),
        ],
    )
    def test_only_a_call_error_that_passes_can_be_tried_again(self, code, later):
        """A missing permission or an oversized request fails the same way on every
        attempt; retried, each document would hold a concurrency slot for nothing."""
        from botocore.exceptions import ClientError

        from idp_common.utils.transient_errors import is_transient_error

        cause = ClientError({"Error": {"Code": code, "Message": "m"}}, "Invoke")
        with pytest.raises(EngineError) as raised:
            KieEngine(invoke=_Engine(cause)).evaluate(TABLE, {"total": 1})
        assert raised.value.code == CODE_INVOKE_FAILED
        assert raised.value.retry_later is later
        assert is_transient_error(raised.value) is later

    @pytest.mark.parametrize(
        "answer",
        [
            {"ok": False, "error": {"code": "COMPILE_FAILED", "message": "no"}},
            {"ok": False, "error": {"code": "MODEL_REFUSED", "message": "no"}},
            _answer(None, status="FAILED"),
        ],
        ids=["compile-failed", "model-refused", "evaluation-failed"],
    )
    def test_a_refusal_or_a_failed_decision_cannot(self, answer):
        from idp_common.utils.transient_errors import is_transient_error

        with pytest.raises(EngineError) as raised:
            KieEngine(invoke=_Engine(answer)).evaluate(TABLE, {"total": 1})
        assert raised.value.retry_later is False
        assert not is_transient_error(raised.value)

    def test_no_engine_function_cannot_either(self, monkeypatch):
        monkeypatch.delenv("IDP_DMN_ENGINE_FUNCTION", raising=False)
        with pytest.raises(EngineError) as raised:
            KieEngine().evaluate(TABLE, {"total": 1})
        assert raised.value.retry_later is False

    def test_a_table_the_translation_refuses_is_not_an_engine_error(self):
        table = TABLE.model_copy(update={"rules": [_rule("r", "x > 1")]})
        with pytest.raises(DecisionTableError) as raised:
            KieEngine(invoke=_Engine(_answer("x"))).evaluate(table, {})
        assert not isinstance(raised.value, EngineError)


class _LambdaClient:
    """A Lambda client whose invoke answers with a function error."""

    def __init__(self, payload: bytes):
        self.payload = payload

    def invoke(self, **kwargs):
        return {"FunctionError": "Unhandled", "Payload": io.BytesIO(self.payload)}


class TestALambdaFunctionError:
    """``ENGINE_ERROR``: the engine's Lambda failed. It can be tried again only when
    the execution environment failed (``errorType`` ``Runtime.*``): the engine's own
    unhandled exception fails the same way again, and a timeout is not retried."""

    def _raised(self, monkeypatch, payload: bytes) -> EngineRefusal:
        import boto3

        monkeypatch.setattr(boto3, "client", lambda *a, **k: _LambdaClient(payload))
        with pytest.raises(EngineRefusal) as raised:
            KieEngine(function_name="engine").evaluate(TABLE, {"total": 1})
        assert raised.value.code == "ENGINE_ERROR"
        return raised.value

    @pytest.mark.parametrize("error_type", ["Runtime.ExitError", "Runtime.Unknown"])
    def test_a_failed_environment_can_be_tried_again(self, monkeypatch, error_type):
        payload = json.dumps(
            {"errorType": error_type, "errorMessage": "Runtime exited"}
        ).encode()
        assert self._raised(monkeypatch, payload).retry_later is True

    @pytest.mark.parametrize(
        "payload",
        [
            json.dumps(
                {"errorType": "java.lang.NullPointerException", "errorMessage": "x"}
            ).encode(),
            json.dumps(
                {"errorType": "Sandbox.Timedout", "errorMessage": "Task timed out"}
            ).encode(),
            b"not json",
            json.dumps(["Runtime.ExitError"]).encode(),
        ],
        ids=["unhandled-exception", "timeout", "not-json", "not-an-object"],
    )
    def test_anything_else_cannot(self, monkeypatch, payload):
        assert self._raised(monkeypatch, payload).retry_later is False
