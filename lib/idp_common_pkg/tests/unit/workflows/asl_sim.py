# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A test-only interpreter for the ASL the workflow compiler emits.

It runs exactly the state types the compiler writes (Pass, Task, Choice, Parallel,
Map, Succeed, Fail) with ``QueryLanguage: JSONata``: Arguments, Assign, Output, Retry,
Catch, Choice rule Assign and top-level Assign on Default, and Parallel branch and
inline Map iteration scopes that read outer variables and refuse to assign one (the
Step Functions rule). A Map runs its items one after another, each through
``ItemSelector``, which reads ``$states.context.Map.Item``.

JSONata is evaluated by ``evaluate``, a small evaluator for the subset the compiler and
these tests write: variables and paths, quoted field names, literals, object and array
constructors, ``? :``, ``and``/``or``, comparisons, ``in``, ``&``, blocks, lambdas, and
``$merge``, ``$exists``, ``$boolean``, ``$sift``, ``$string``, ``$parse``, ``$lookup``,
``$append`` and ``$filter``. ``$states.context`` carries ``State.EnteredTime`` and a
``Task.Token`` per state entered, for the run_profile tasks that wait for a token.
Its semantics follow the JSONata documentation as written here; they are NOT Step
Functions' JSONata, and a test that passes here proves the data flow and the case-store
recording, not how Step Functions evaluates the same text.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional


class _Undefined:
    def __repr__(self) -> str:
        return "undefined"


UNDEF = _Undefined()


class JsonataError(ValueError):
    pass


_TOKEN = re.compile(
    r"\s*(?:(?P<comment>/\*.*?\*/)|(?P<num>\d+(?:\.\d+)?)|(?P<var>\$[A-Za-z0-9_]*)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<str>'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")"
    r"|(?P<tick>`[^`]*`)|(?P<op>:=|!=|>=|<=|[=<>&+\-*/?:.,;()\[\]{}]))",
    re.DOTALL,
)


def _tokens(text: str) -> list[tuple[str, Any]]:
    out, pos = [], 0
    text = text.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match or match.end() == pos:
            raise JsonataError(f"cannot read {text[pos : pos + 20]!r}")
        pos = match.end()
        kind = match.lastgroup or ""
        value: Any = match.group(kind)
        if kind == "comment":
            continue
        if kind == "str":
            value = re.sub(
                r"\\(.)",
                lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)),
                value[1:-1],
            )
        elif kind == "tick":
            kind, value = "name", value[1:-1]
        elif kind == "num":
            value = float(value) if "." in value else int(value)
        out.append((kind, value))
    out.append(("end", None))
    return out


class _Parser:
    def __init__(self, text: str) -> None:
        self.toks = _tokens(text)
        self.i = 0

    def peek(self, value: Any = None, kind: Optional[str] = None) -> bool:
        k, v = self.toks[self.i]
        return (
            (value is None or v == value) and (kind is None or k == kind) and k != "end"
        )

    def take(self, value: Any = None) -> tuple[str, Any]:
        tok = self.toks[self.i]
        if value is not None and tok[1] != value:
            raise JsonataError(f"expected {value!r}, got {tok[1]!r}")
        self.i += 1
        return tok

    def parse(self):
        node = self.expr()
        if self.toks[self.i][0] != "end":
            raise JsonataError(f"unexpected {self.toks[self.i][1]!r}")
        return node

    def expr(self):
        cond = self.binary(0)
        if self.peek("?", "op"):
            self.take("?")
            yes = self.expr()
            self.take(":")
            no = self.expr()
            return ("if", cond, yes, no)
        return cond

    LEVELS = [
        ("or",),
        ("and",),
        ("=", "!=", ">", "<", ">=", "<=", "in"),
        ("&",),
        ("+", "-"),
        ("*", "/"),
    ]

    def binary(self, level: int):
        if level == len(self.LEVELS):
            return self.postfix()
        left = self.binary(level + 1)
        while self.toks[self.i][1] in self.LEVELS[level] and self.toks[self.i][0] in (
            "op",
            "name",
        ):
            op = self.take()[1]
            left = ("bin", op, left, self.binary(level + 1))
        return left

    def postfix(self):
        node = self.primary()
        while True:
            if self.peek(".", "op"):
                self.take()
                kind, value = self.take()
                if kind not in ("name", "str"):
                    raise JsonataError(f"bad field {value!r}")
                node = ("field", node, value)
            elif self.peek("[", "op"):
                self.take()
                index = self.expr()
                self.take("]")
                node = ("index", node, index)
            elif self.peek("(", "op") and node[0] == "var":
                self.take()
                args = []
                while not self.peek(")", "op"):
                    args.append(self.expr())
                    if self.peek(",", "op"):
                        self.take()
                self.take(")")
                node = ("call", node[1], args)
            else:
                return node

    def primary(self):
        kind, value = self.take()
        if kind == "var":
            if self.peek(":=", "op"):
                self.take()
                return ("bind", value[1:], self.expr())
            return ("var", value[1:])
        if kind in ("str", "num"):
            return ("lit", value)
        if kind == "name" and value in ("true", "false", "null"):
            return ("lit", {"true": True, "false": False, "null": None}[value])
        if kind == "name" and value == "function":
            self.take("(")
            params = []
            while not self.peek(")", "op"):
                params.append(self.take()[1][1:])
                if self.peek(",", "op"):
                    self.take()
            self.take(")")
            self.take("{")
            body = self.expr()
            self.take("}")
            return ("lambda", params, body)
        if value == "-" and kind == "op":
            return ("bin", "-", ("lit", 0), self.primary())
        if value == "{":
            pairs = []
            while not self.peek("}", "op"):
                key = self.expr()
                self.take(":")
                pairs.append((key, self.expr()))
                if self.peek(",", "op"):
                    self.take()
            self.take("}")
            return ("obj", pairs)
        if value == "[":
            items = []
            while not self.peek("]", "op"):
                items.append(self.expr())
                if self.peek(",", "op"):
                    self.take()
            self.take("]")
            return ("arr", items)
        if value == "(":
            body = [self.expr()]
            while self.peek(";", "op"):
                self.take()
                body.append(self.expr())
            self.take(")")
            return ("block", body)
        raise JsonataError(f"unexpected {value!r}")


def _truthy(value: Any) -> bool:
    if value is UNDEF or value is None:
        return False
    if isinstance(value, (list, dict, str)):
        return len(value) > 0
    return bool(value)


def _get(value: Any, name: str) -> Any:
    if isinstance(value, dict):
        return value.get(name, UNDEF)
    if isinstance(value, list):
        found = [_get(v, name) for v in value]
        found = [v for v in found if v is not UNDEF]
        return found if found else UNDEF
    return UNDEF


def evaluate(text: str, variables: Callable[[str], Any]) -> Any:
    """Evaluate JSONata ``text`` (no delimiters); ``variables(name)`` resolves ``$name``."""
    return _eval(_Parser(text).parse(), variables, {})


def _eval(node, lookup, local) -> Any:
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "var":
        if node[1] in local:
            return local[node[1]]
        return lookup(node[1])
    if kind == "bind":
        local[node[1]] = _eval(node[2], lookup, local)
        return local[node[1]]
    if kind == "block":
        inner = dict(local)
        value = UNDEF
        for item in node[1]:
            value = _eval(item, lookup, inner)
        return value
    if kind == "field":
        return _get(_eval(node[1], lookup, local), node[2])
    if kind == "index":
        base = _eval(node[1], lookup, local)
        index = _eval(node[2], lookup, local)
        if isinstance(base, list) and isinstance(index, int):
            return base[index] if -len(base) <= index < len(base) else UNDEF
        raise JsonataError("only integer indexes of arrays are supported")
    if kind == "obj":
        out = {}
        for key, value in node[1]:
            k = _eval(key, lookup, local)
            v = _eval(value, lookup, local)
            if v is not UNDEF:
                out[k] = v
        return out
    if kind == "arr":
        values = [_eval(item, lookup, local) for item in node[1]]
        return [v for v in values if v is not UNDEF]
    if kind == "if":
        branch = node[2] if _truthy(_eval(node[1], lookup, local)) else node[3]
        return _eval(branch, lookup, local)
    if kind == "lambda":
        return node
    if kind == "bin":
        op = node[1]
        if op in ("and", "or"):
            left = _truthy(_eval(node[2], lookup, local))
            if op == "and" and not left:
                return False
            if op == "or" and left:
                return True
            return _truthy(_eval(node[3], lookup, local))
        left, right = _eval(node[2], lookup, local), _eval(node[3], lookup, local)
        if op in ("=", "!="):
            if left is UNDEF or right is UNDEF:
                return False
            return (left == right) == (op == "=")
        if op == "in":
            if left is UNDEF or right is UNDEF:
                return False
            return left in (right if isinstance(right, list) else [right])
        if op == "&":
            return "".join(
                "" if v is UNDEF else v if isinstance(v, str) else json.dumps(v)
                for v in (left, right)
            )
        if left is UNDEF or right is UNDEF:
            return UNDEF
        if op in (">", "<", ">=", "<="):
            return {
                ">": left > right,
                "<": left < right,
                ">=": left >= right,
                "<=": left <= right,
            }[op]
        return {
            "+": lambda: left + right,
            "-": lambda: left - right,
            "*": lambda: left * right,
            "/": lambda: left / right,
        }[op]()
    if kind == "call":
        return _call(node[1], [_eval(a, lookup, local) for a in node[2]], lookup, local)
    raise JsonataError(f"cannot evaluate {kind}")


def _call(name: str, args: list[Any], lookup, local) -> Any:
    if name == "merge":
        out: dict = {}
        for item in args[0] if isinstance(args[0], list) else [args[0]]:
            if item is UNDEF:
                continue
            if not isinstance(item, dict):
                raise JsonataError("$merge takes objects")
            out.update(item)
        return out
    if name == "exists":
        return args[0] is not UNDEF
    if name == "boolean":
        return _truthy(args[0])
    if name == "string":
        return (
            args[0]
            if isinstance(args[0], str)
            else json.dumps(args[0], separators=(",", ":"))
        )
    if name == "parse":
        return json.loads(args[0])
    if name == "lookup":
        return _get(args[0], args[1])
    if name == "sift":
        obj, fn = args
        if not isinstance(obj, dict):
            return UNDEF
        _, params, body = fn
        out = {}
        for k, v in obj.items():
            inner = dict(local)
            inner.update(dict(zip(params, [v, k])))
            if _truthy(_eval(body, lookup, inner)):
                out[k] = v
        return out if out else UNDEF
    if name == "append":
        first, second = args
        if first is UNDEF:
            return second
        if second is UNDEF:
            return first
        first = first if isinstance(first, list) else [first]
        return first + (second if isinstance(second, list) else [second])
    if name == "filter":
        items, fn = args
        if items is UNDEF:
            return UNDEF
        _, params, body = fn
        kept = []
        for index, item in enumerate(items if isinstance(items, list) else [items]):
            inner = dict(local)
            inner.update(dict(zip(params, [item, index])))
            if _truthy(_eval(body, lookup, inner)):
                kept.append(item)
        # JSONata's sequences: none is undefined, one is the item itself.
        if not kept:
            return UNDEF
        return kept[0] if len(kept) == 1 else kept
    raise JsonataError(f"${name} is not in this evaluator's subset")


# ---------------------------------------------------------------------------
# ASL
# ---------------------------------------------------------------------------

_EXPR = re.compile(r"^\{%(.*)%\}$", re.DOTALL)


class StatesError(Exception):
    def __init__(self, error: str, cause: str = "") -> None:
        super().__init__(f"{error}: {cause}")
        self.error = error
        self.cause = cause


class _Scope:
    def __init__(self, parent: Optional["_Scope"] = None) -> None:
        self.parent = parent
        self.values: dict[str, Any] = {}

    def get(self, name: str) -> Any:
        scope: Optional[_Scope] = self
        while scope is not None:
            if name in scope.values:
                return scope.values[name]
            scope = scope.parent
        raise JsonataError(f"variable ${name} is not assigned")

    def assign(self, values: dict[str, Any]) -> None:
        outer = self.parent
        while outer is not None:
            clash = set(values) & set(outer.values)
            if clash:
                raise AssertionError(
                    f"an inner scope assigns {sorted(clash)}, which an outer scope holds; "
                    "Step Functions refuses that"
                )
            outer = outer.parent
        self.values.update(values)


class Machine:
    """Runs an ASL document. ``invoke(resource, arguments)`` is each Task's call."""

    def __init__(self, asl: dict[str, Any], invoke: Callable[[str, Any], Any]) -> None:
        assert asl.get("QueryLanguage") == "JSONata"
        self.asl = asl
        self.invoke = invoke
        self.visited: list[str] = []
        self.top: Optional[_Scope] = None

    def run(self, payload: Any) -> Any:
        self.top = _Scope()
        return self._run(self.asl, payload, self.top)

    def _value(self, template: Any, states: dict[str, Any], scope: _Scope) -> Any:
        if isinstance(template, str):
            match = _EXPR.match(template)
            if not match:
                return template

            def lookup(name: str) -> Any:
                return states if name == "states" else scope.get(name)

            try:
                value = evaluate(match.group(1), lookup)
            except JsonataError as error:
                raise StatesError("States.QueryEvaluationError", str(error)) from error
            if value is UNDEF:
                raise StatesError(
                    "States.QueryEvaluationError", f"{template} is undefined"
                )
            return value
        if isinstance(template, dict):
            return {k: self._value(v, states, scope) for k, v in template.items()}
        if isinstance(template, list):
            return [self._value(v, states, scope) for v in template]
        return template

    def _assign(self, block: Optional[dict], states: dict, scope: _Scope) -> None:
        if block:
            scope.assign({k: self._value(v, states, scope) for k, v in block.items()})

    def _run(self, body: dict[str, Any], payload: Any, scope: _Scope) -> Any:
        name = body["StartAt"]
        current = payload
        for _ in range(500):
            state = body["States"][name]
            self.visited.append(name)
            entered = len(self.visited)
            states: dict[str, Any] = {
                "input": current,
                "context": {
                    "State": {"Name": name, "EnteredTime": f"entered-{entered}"},
                    "Task": {"Token": f"token-{entered}"},
                },
            }
            kind = state["Type"]
            if kind == "Succeed":
                return current
            if kind == "Fail":
                raise StatesError(
                    state.get("Error", ""),
                    self._value(state.get("Cause", ""), states, scope),
                )
            if kind == "Choice":
                target = None
                for rule in state["Choices"]:
                    if self._value(rule["Condition"], states, scope) is True:
                        self._assign(rule.get("Assign"), states, scope)
                        target = rule["Next"]
                        break
                if target is None:
                    self._assign(state.get("Assign"), states, scope)
                    target = state["Default"]
                name = target
                continue
            if kind == "Pass":
                output = (
                    self._value(state["Output"], states, scope)
                    if "Output" in state
                    else current
                )
                self._assign(state.get("Assign"), states, scope)
            elif kind in ("Task", "Parallel", "Map"):
                try:
                    if kind == "Task":
                        result = self._task(state, states, scope)
                    elif kind == "Map":
                        result = self._map(state, states, scope)
                    else:
                        result = [
                            self._run(branch, current, _Scope(scope))
                            for branch in state["Branches"]
                        ]
                    states["result"] = result
                    output = (
                        self._value(state["Output"], states, scope)
                        if "Output" in state
                        else result
                    )
                    self._assign(state.get("Assign"), states, scope)
                except StatesError as error:
                    catch = next(
                        (
                            c
                            for c in state.get("Catch", [])
                            if "States.ALL" in c["ErrorEquals"]
                            or error.error in c["ErrorEquals"]
                        ),
                        None,
                    )
                    if catch is None:
                        raise
                    states["errorOutput"] = {"Error": error.error, "Cause": error.cause}
                    current = (
                        self._value(catch["Output"], states, scope)
                        if "Output" in catch
                        else states["errorOutput"]
                    )
                    self._assign(catch.get("Assign"), states, scope)
                    name = catch["Next"]
                    continue
            else:
                raise AssertionError(f"the compiler does not emit {kind}")
            if state.get("End"):
                return output
            current, name = output, state["Next"]
        raise AssertionError("more than 500 transitions")

    def _map(self, state: dict, states: dict, scope: _Scope) -> list[Any]:
        items = self._value(state["Items"], states, scope)
        if not isinstance(items, list):
            raise StatesError("States.QueryEvaluationError", "Items is not an array")
        out = []
        for index, value in enumerate(items):
            context = dict(
                states["context"], Map={"Item": {"Index": index, "Value": value}}
            )
            selector = state.get("ItemSelector", "{% $states.context.Map.Item.Value %}")
            item = self._value(selector, dict(states, context=context), scope)
            out.append(self._run(state["ItemProcessor"], item, _Scope(scope)))
        return out

    def _task(self, state: dict, states: dict, scope: _Scope) -> Any:
        arguments = json.loads(
            json.dumps(self._value(state.get("Arguments", {}), states, scope))
        )
        retries = {
            e: r["MaxAttempts"]
            for r in state.get("Retry", [])
            for e in r["ErrorEquals"]
        }
        attempt = 0
        while True:
            try:
                return json.loads(json.dumps(self.invoke(state["Resource"], arguments)))
            except Exception as error:  # noqa: BLE001 - becomes a States error, as Lambda's
                name = type(error).__name__
                if name in retries and attempt < retries[name]:
                    attempt += 1
                    continue
                raise StatesError(
                    name, json.dumps({"errorType": name, "errorMessage": str(error)})
                ) from error
