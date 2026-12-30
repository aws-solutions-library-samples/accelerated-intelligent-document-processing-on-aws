# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``kie`` engine: Apache KIE Drools DMN, run in the DMN engine stack's Lambda.

Where ``builtin`` evaluates one FIRST-policy table over S-FEEL unary tests, ``kie`` evaluates
whole DMN models: every hit policy, full FEEL (arithmetic, dates, functions, contexts),
literal expressions, business knowledge models and decision requirement graphs. Numbers are
exact decimals end to end: ``Decimal`` here, FEEL's decimal on the engine side, and plain
decimal text on the wire between them, never a binary float.

Two entry points:

* ``KieEngine.evaluate(table, context)`` implements the ``Engine`` protocol, so a
  ``DecisionTable`` can name ``engine="kie"`` and be evaluated by ``decision_tables.evaluate``
  like any other table, with the answers ``builtin`` gives (see :func:`table_model`).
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
from fractions import Fraction
from typing import Any, Optional

from .models import DecisionResult, DecisionTable, DecisionTableError, EngineError
from .sfeel import (
    BOOLEAN,
    DATE,
    NUMBER,
    STRING,
    Comparison,
    Endpoint,
    Interval,
    NullTest,
    PositiveTest,
    UnaryTests,
    parse,
    reading,
)

KIE = "kie"
ENGINE_FUNCTION_ENV = "IDP_DMN_ENGINE_FUNCTION"

Invoker = Callable[[dict[str, Any]], dict[str, Any]]

# Why ``KieEngine.evaluate`` could not answer (``EngineError.code``), beside the codes the
# engine itself answers with (``MODEL_REFUSED``, ``COMPILE_FAILED``, ``BAD_REQUEST``) and
# ``ENGINE_ERROR`` for a Lambda function error.
CODE_NOT_CONFIGURED = "NOT_CONFIGURED"
CODE_INVOKE_FAILED = "INVOKE_FAILED"
CODE_EVALUATION_FAILED = "EVALUATION_FAILED"
CODE_ENGINE_ERROR = "ENGINE_ERROR"

#: A Lambda function error whose ``errorType`` starts with this is the engine's
#: execution environment failing (the process exited or was killed), not the engine
#: answering: Lambda replaces the environment, so the same call can succeed. An
#: unhandled exception of the engine's own, or a timeout, is not retried.
RUNTIME_ERROR_PREFIX = "Runtime."

#: Lambda ``Invoke`` errors that pass by themselves, beside the ones
#: ``idp_common.utils.transient_errors`` knows for every service (throttling, a bare
#: 5xx, a timeout, a dropped connection). ``ResourceNotFoundException`` is here for a
#: stack update that is still creating the engine or its alias: an engine that stays
#: missing costs the caller's retries, which are bounded. Every other error is final,
#: among them a missing permission, a KMS key Lambda cannot use, and a request that is
#: invalid or too large: the same call fails the same way.
RETRYABLE_INVOKE_ERRORS = frozenset(
    {
        "ServiceException",
        "ResourceNotFoundException",
        "ResourceNotReadyException",
        "ResourceConflictException",
        "CodeArtifactUserPendingException",
        "SnapStartNotReadyException",
        "SnapStartTimeoutException",
        "ENINotReadyException",
        "EC2UnexpectedException",
        "SubnetIPAddressLimitReachedException",
    }
)


def _call_can_succeed_later(error: Exception) -> bool:
    """Whether a call to the engine that raised ``error`` can succeed in a moment."""
    from botocore.exceptions import ClientError

    from idp_common.utils.transient_errors import is_transient_error

    if (
        isinstance(error, ClientError)
        and error.response.get("Error", {}).get("Code") in RETRYABLE_INVOKE_ERRORS
    ):
        return True
    return is_transient_error(error)


class EngineRefusal(EngineError):
    """The engine refused the models or the request. ``code`` and ``findings`` say why."""

    def __init__(
        self,
        code: str,
        message: str,
        findings: Optional[list[dict]] = None,
        *,
        retry_later: bool = False,
    ) -> None:
        super().__init__(
            f"{code}: {message}", engine=KIE, code=code, retry_later=retry_later
        )
        self.findings = findings or []


def _function_error_type(payload: bytes) -> str:
    """The ``errorType`` of a Lambda function error's payload, or ``""``."""
    try:
        error = json.loads(payload)
    except ValueError:
        return ""
    return str(error.get("errorType") or "") if isinstance(error, dict) else ""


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
        return self._rules(decision, "matchedRules")

    def selected_rules(self, decision: str) -> list[str]:
        """Rule ids the hit policy selected from those matched: for FIRST, the first."""
        return self._rules(decision, "selectedRules")

    def _rules(self, decision: str, key: str) -> list[str]:
        return [
            rule
            for event in self.trace
            if event.get("kind") == "decision_table" and event.get("node") == decision
            for rule in event.get(key, [])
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
            raise EngineRefusal(
                CODE_ENGINE_ERROR,
                payload.decode("utf-8", "replace")[:2000],
                retry_later=_function_error_type(payload).startswith(
                    RUNTIME_ERROR_PREFIX
                ),
            )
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
                error.get("code", CODE_ENGINE_ERROR),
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
        """The ``Engine`` protocol: one table, any hit policy, through the engine Lambda.

        A FIRST table answers as ``builtin`` answers it (see :func:`table_model`).

        Raises:
            DecisionTableError: the table cannot be written for the engine (the same
                tables ``builtin`` refuses, and ``allowed_values``).
            EngineError: the engine could not answer: it is not configured, the call
                failed, the engine refused the model, or the decision did not evaluate.
                ``code`` says which, and ``retry_later`` whether the same call can
                succeed in a moment (a call that failed for a cause that passes, or
                an engine environment that failed).
        """
        model = table_model(table)
        values = {
            column.expression: context.get(column.expression) for column in table.inputs
        }
        try:
            self._invoker()
        except DecisionTableError as error:
            raise EngineError(
                str(error), engine=KIE, code=CODE_NOT_CONFIGURED
            ) from error
        try:
            evaluation = self.evaluate_model(
                {table.id: model.xml},
                model.context(values),
                decisions=[MODEL_DECISION],
            )
        except EngineError:
            raise
        except Exception as error:  # noqa: BLE001 — the call failed: kept as the cause
            # The call did not reach the engine. Throttled, timed out or a connection
            # that failed, the same call can succeed in a moment; denied or refused,
            # it cannot.
            raise EngineError(
                f"the kie engine could not be called for table {table.id!r}: {error}",
                engine=KIE,
                code=CODE_INVOKE_FAILED,
                retry_later=_call_can_succeed_later(error),
            ) from error
        decision = evaluation.decisions.get(MODEL_DECISION)
        if decision is None or decision.status != "SUCCEEDED":
            messages = "; ".join(
                m.get("text", "") for m in (decision.messages if decision else [])
            )
            raise EngineError(
                f"table {table.id!r} did not evaluate: {messages}",
                engine=KIE,
                code=CODE_EVALUATION_FAILED,
            )
        result = decision.result
        if len(table.outputs) == 1:
            outputs = {table.outputs[0].name: result}
        elif isinstance(result, dict):
            outputs = {output.name: result.get(output.name) for output in table.outputs}
        elif result is None:
            outputs = {output.name: None for output in table.outputs}
        else:
            # A multi-output COLLECT/RULE ORDER result is a list of rows.
            outputs = {"rows": result}
        selected = evaluation.selected_rules(MODEL_DECISION)
        return DecisionResult(
            matched_rule_id=model.rule_id(selected[0]) if len(selected) == 1 else "",
            default_used=not evaluation.matched_rules(MODEL_DECISION),
            outputs=outputs,
            inputs_used=values,
        )


def _models(models: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"name": name, "xml": xml} for name, xml in models.items()]


#: The decision's id and name in a table's model. The table's own id and name are not
#: always valid XML ids or FEEL names, and the engine's answers are mapped back.
MODEL_DECISION = "decision"

# ---------------------------------------------------------------------------
# A decision table as a model whose answers are the builtin engine's.
#
# FEEL compares values of one type only: in KIE ``"12000" > 10000`` and ``"a" = 1`` are
# null, where ``builtin`` reads a numeric string as its number and calls the second
# false. So the comparison's operands are made to have one type before the engine sees
# them: each input is sent as its *readings*, one per kind of literal its column's tests
# use, each made by the builtin engine's own reader (``sfeel.reading``) and null when the
# value is not of that kind. A test then compares a reading with a literal of the same
# kind, or compares null, and FEEL's three-valued logic is the builtin engine's:
#
# * ``= x`` and ``!= x`` are always true or false (``null = x`` is false in FEEL);
# * an ordering test or a range is null on a null reading, and so unknown;
# * a list of tests is ``or``: true when one is, else null when one is, else false;
# * ``not(...)`` of null is null;
# * an ordering test on a boolean is unknown, as ``builtin`` has it; FEEL would order them.
#
# A rule's entry holds only when its test is true, so each entry is ``(...) = true``.
# A quantified column (``any``, ``all``) is sent as a list of readings, one per element,
# and its entry quantifies the test with FEEL's ``some`` and ``every``. ``all`` needs a
# non-empty list, as in ``builtin``. A value that is not a list is sent as a list of
# that one value, which gives the builtin engine's answer for both quantifiers.
#
# Numbers are sent as exact decimals: a numeric string or a ``Decimal`` as written, an
# integer as itself, and a float as its shortest decimal form, which is how ``builtin``
# reads one and is the number a JSON document wrote. Dates are sent as ISO text and
# compared as text, which orders as dates do.
# ---------------------------------------------------------------------------

_READING_KEY = {
    NUMBER: "as_number",
    STRING: "as_string",
    BOOLEAN: "as_boolean",
    DATE: "as_date",
}
_IS_NULL = "is_null"
_ITEM = "item"
_QUANTIFIERS = ("any", "all")


@dataclass(frozen=True)
class _InputData:
    """One input data element of the model: what is sent for one input expression."""

    name: str
    expression: str
    quantified: bool
    #: The literal kinds the tests on this expression compare with.
    kinds: tuple[str, ...]
    #: A test on this expression is ``null``.
    null_test: bool

    def readings(self, value: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.null_test:
            out[_IS_NULL] = value is None
        for kind in self.kinds:
            out[_READING_KEY[kind]] = _wire_reading(kind, value)
        return out

    def encode(self, value: Any) -> Any:
        if not self.quantified:
            return self.readings(value)
        items = value if isinstance(value, list) else [value]
        return [self.readings(item) for item in items]


@dataclass(frozen=True)
class TableModel:
    """A table written as a DMN model, and how to send it a context and read its answer."""

    xml: str
    inputs: tuple[_InputData, ...]
    #: The table's rule ids, in order; the model's rules are ``rule_1``, ``rule_2``, ….
    rule_ids: tuple[str, ...]

    @property
    def names(self) -> dict[str, str]:
        """Input expression to the name of the input data element that carries it."""
        return {item.expression: item.name for item in self.inputs}

    def context(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """The engine's context for input values keyed by expression."""
        return {
            item.name: item.encode(values.get(item.expression)) for item in self.inputs
        }

    def rule_id(self, model_rule_id: str) -> str:
        """The table's id for a rule id the engine reported."""
        prefix = "rule_"
        if model_rule_id.startswith(prefix) and model_rule_id[len(prefix) :].isdigit():
            position = int(model_rule_id[len(prefix) :])
            if 1 <= position <= len(self.rule_ids):
                return self.rule_ids[position - 1]
        return ""


def _wire_reading(kind: str, value: Any) -> Any:
    """``value`` read as a literal of ``kind`` by the builtin reader, as the engine takes it."""
    found = reading(kind, value)
    if found is None:
        return None
    if kind == NUMBER:
        return _exact_decimal(value, found)
    if kind == DATE:
        return found.isoformat()
    return found


def _exact_decimal(value: Any, exact: Fraction) -> Decimal:
    if isinstance(value, float):
        return Decimal(float.__repr__(value))
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        return Decimal(value.strip())
    denominator, scale = exact.denominator, 0
    while denominator % 10 == 0:
        denominator, scale = denominator // 10, scale + 1
    for factor in (2, 5):
        while denominator % factor == 0:
            denominator, scale = denominator // factor, scale + 1
    if denominator != 1:
        raise DecisionTableError(f"{value!r} has no exact decimal form")
    return Decimal(exact.numerator * 10**scale // exact.denominator).scaleb(-scale)


def _feel_literal(endpoint: Endpoint) -> str:
    if endpoint.kind == DATE:
        return f'"{endpoint.value.isoformat()}"'
    # A number, a string or true/false: S-FEEL's literal is FEEL's, as written.
    return endpoint.text


def _feel_positive(test: PositiveTest, value: str) -> str:
    if isinstance(test, NullTest):
        return f"{value}.{_IS_NULL}"
    if isinstance(test, Comparison):
        if test.op not in ("=", "!=") and test.endpoint.kind == BOOLEAN:
            return "null"
        operand = f"{value}.{_READING_KEY[test.endpoint.kind]}"
        return f"{operand} {test.op} {_feel_literal(test.endpoint)}"
    if isinstance(test, Interval):
        operand = f"{value}.{_READING_KEY[test.low.kind]}"
        low = ">=" if test.low_closed else ">"
        high = "<=" if test.high_closed else "<"
        return (
            f"{operand} {low} {_feel_literal(test.low)} and "
            f"{operand} {high} {_feel_literal(test.high)}"
        )
    raise DecisionTableError(f"a test the kie engine cannot write: {test!r}")


def _feel_tests(tests: UnaryTests, value: str) -> str:
    """The tests as one FEEL boolean expression over ``value``'s readings."""
    parts = [_feel_positive(test, value) for test in tests.tests]
    body = parts[0] if len(parts) == 1 else " or ".join(f"({part})" for part in parts)
    return f"not({body})" if tests.negated else body


def _feel_entry(entry: str, quantifier: str) -> str:
    """A rule's input entry as a FEEL unary test over ``?``, the input's readings."""
    tests = parse(entry)
    if tests.any_value:
        return "-"
    if quantifier == "any":
        return f"some {_ITEM} in ? satisfies (({_feel_tests(tests, _ITEM)}) = true)"
    if quantifier == "all":
        return (
            f"count(?) > 0 and (every {_ITEM} in ? satisfies "
            f"(({_feel_tests(tests, _ITEM)}) = true))"
        )
    return f"({_feel_tests(tests, '?')}) = true"


def table_model(table: DecisionTable) -> TableModel:
    """A ``DecisionTable`` as a DMN model KIE compiles, whose answers are ``builtin``'s.

    One input data element per distinct input expression (and quantifier), named
    ``in_<n>`` because an expression is a context key, not a FEEL name. Each carries the
    value's readings (see above), and each rule's entry is rewritten over them. The
    decision is ``decision`` and the rules ``rule_<n>``; :class:`TableModel` maps the
    engine's answer back.

    Raises:
        DecisionTableError: a rule without one entry per input and per output, an
            entry that is not an S-FEEL unary test (``UnaryTestSyntaxError``), a
            quantifier other than ``any`` or ``all``, or ``allowed_values``, which this
            translation does not write.
    """
    from .dmn import write_decision_table

    for rule in table.rules:
        if len(rule.input_entries) != len(table.inputs) or len(
            rule.output_entries
        ) != len(table.outputs):
            raise DecisionTableError(
                f"Rule {rule.id!r} of table {table.id!r} does not have one "
                f"entry per input and per output"
            )
    keys: list[tuple[str, bool]] = []
    kinds: dict[tuple[str, bool], set[str]] = {}
    null_tests: dict[tuple[str, bool], bool] = {}
    for position, column in enumerate(table.inputs):
        if column.quantifier and column.quantifier not in _QUANTIFIERS:
            raise DecisionTableError(
                f"input {column.id!r} has the quantifier {column.quantifier!r}; "
                f"use one of {', '.join(_QUANTIFIERS)}"
            )
        if column.allowed_values:
            raise DecisionTableError(
                f"input {column.id!r} has allowed values, which the kie engine's "
                "translation of a table does not write"
            )
        key = (column.expression, bool(column.quantifier))
        if key not in kinds:
            keys.append(key)
            kinds[key], null_tests[key] = set(), False
        for rule in table.rules:
            tests = parse(rule.input_entries[position])
            kinds[key] |= tests.literal_kinds()
            null_tests[key] |= any(isinstance(t, NullTest) for t in tests.tests)
    inputs = tuple(
        _InputData(
            name=f"in_{index}",
            expression=key[0],
            quantified=key[1],
            kinds=tuple(sorted(kinds[key])),
            null_test=null_tests[key],
        )
        for index, key in enumerate(keys, start=1)
    )
    name_of = {(item.expression, item.quantified): item.name for item in inputs}

    renamed = table.model_copy(deep=True)
    renamed.id = renamed.name = MODEL_DECISION
    for column in renamed.inputs:
        column.expression = name_of[(column.expression, bool(column.quantifier))]
        column.type_ref = ""
    for position, rule in enumerate(renamed.rules, start=1):
        rule.id = f"rule_{position}"
        rule.input_entries = [
            _feel_entry(entry, column.quantifier)
            for entry, column in zip(rule.input_entries, table.inputs)
        ]
    xml = write_decision_table(
        renamed, dmn_version="1.5", input_data=[item.name for item in inputs]
    )
    return TableModel(
        xml=xml,
        inputs=inputs,
        rule_ids=tuple(rule.id for rule in table.rules),
    )
