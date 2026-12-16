# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Routing tables, and input values, that the builtin and kie engines must route alike.

``test_routing_kie_parity`` evaluates every case with both engines. The kie engine's
answers are the real engine's, recorded beside it: each table's model is
``nested/workflows/src/dmn_engine/src/test/resources/routing/<table>.dmn`` and its cases,
requests and responses, are ``routing/<table>.json`` there. The engine's JUnit suite
(``GoldenResponsesTest``) evaluates each recorded request again on every engine build and
fails when an answer drifts, so the responses here stay the engine's.

After a change to the tables or cases below, or to how ``decision_tables.kie`` writes a
table, write the requests again and let the engine answer them::

    cd lib/idp_common_pkg && python -m tests.unit.review_queues.kie_parity_cases
    make -C nested/workflows golden

The second command runs Maven in Docker (``maven:3-amazoncorretto-21``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

from idp_common.config.routing_models import (
    RoutingAction,
    RoutingCondition,
    RoutingConfig,
    RoutingDefaultOutcome,
    RoutingRule,
    RoutingTable,
)
from idp_common.decision_tables.kie import (
    MODEL_DECISION,
    dumps_exact,
    loads_exact,
    table_model,
)
from idp_common.review_queues.routing_dmn import expression_for, to_decision_table

REPO = Path(__file__).resolve().parents[5]
SHOWCASE = REPO / "config_library/unified/review-routing-showcase/config.yaml"
RECORDED = REPO / "nested/workflows/src/dmn_engine/src/test/resources/routing"


@dataclass(frozen=True)
class Case:
    name: str
    values: Mapping[str, Any]
    #: The engines are known to differ here, for the reason given (see the module
    #: comment in ``decision_tables.kie``): each engine's own answer is asserted.
    differs: str = ""
    #: The rule each engine matches, when ``differs`` is set: ``(builtin, kie)``.
    rules: tuple[str, str] = ("", "")


@dataclass(frozen=True)
class ParityTable:
    name: str
    table: RoutingTable
    cases: tuple[Case, ...] = field(default=())
    #: Rules the table holds to show that no value matches them.
    never_matches: tuple[str, ...] = ()


def _expr(input_name: str, path: str = "", aggregate: str = "any") -> str:
    return expression_for(
        RoutingCondition(input=input_name, path=path, aggregate=aggregate, test="-")
    )


def _rule(rule_id: str, queue: str, *conditions: tuple[str, str, str, str]):
    return RoutingRule(
        id=rule_id,
        label=rule_id,
        conditions=[
            RoutingCondition(input=i, path=p, aggregate=a, test=t)
            for i, p, a, t in conditions
        ],
        actions=[RoutingAction(type="review_queue", queue=queue)],
        reason=f"{rule_id} matched",
    )


def _table(table_id: str, *rules: RoutingRule) -> RoutingTable:
    return RoutingTable(
        id=table_id,
        rules=list(rules),
        default_outcome=RoutingDefaultOutcome(actions=[], reason="nothing matched"),
    )


def showcase_table() -> RoutingTable:
    """The routing table of the review-routing showcase configuration preset."""
    config = yaml.safe_load(SHOWCASE.read_text(encoding="utf-8"))
    return RoutingConfig(**config["routing"]).tables[0]


# --- The built-in table, as a profile without routing rules has it. ----------------

REVIEWED = _expr("reviewed")
FAILED = _expr("extraction_failed_count")
ALERTS = _expr("confidence_alert_count")
ROUTE_MISSING = _expr("route_missing_required_fields")
MISSING = _expr("missing_required_field_count")

_CLEAN = {REVIEWED: False, FAILED: 0, ALERTS: 0, ROUTE_MISSING: True, MISSING: 0}

BUILTIN = ParityTable(
    "builtin",
    RoutingTable(),
    (
        Case("clean", _CLEAN),
        Case("failed-extraction", {**_CLEAN, FAILED: 1}),
        Case("alerts", {**_CLEAN, ALERTS: 3}),
        Case("failed-and-alerts-first-wins", {**_CLEAN, FAILED: 2, ALERTS: 3}),
        Case("missing-required", {**_CLEAN, MISSING: 2}),
        Case("missing-but-not-routed", {**_CLEAN, MISSING: 2, ROUTE_MISSING: False}),
        Case("reviewed", {**_CLEAN, REVIEWED: True, ALERTS: 3, FAILED: 1}),
        Case("nothing-read", {}),
    ),
)

# --- The showcase preset's table. -----------------------------------------------------

INVOICE_TYPE = _expr("field_value", "Scenario-Invoice:InvoiceType")
HAS_PO = _expr("class_present", "Scenario-Purchase-Order")
NET_VERDICT = _expr("policy_rule_verdict", "scenario_invoice_checks.net_amount_matches")
VENDOR = _expr("field_value", "Scenario-Invoice:Vendor")
HAS_INVOICE = _expr("class_present", "Scenario-Invoice")
TERMS = _expr("field_value", "Scenario-Invoice:PaymentTerms", "count")
CLASSES = _expr("section_classes")
FAILED_RULES = _expr("failed_policy_rule_count")
GROSS = _expr("field_value", "Invoice:GrossTotal")

_QUIET = {
    REVIEWED: False,
    INVOICE_TYPE: ["Standard"],
    HAS_PO: True,
    NET_VERDICT: "pass",
    VENDOR: ["AnyCompany Office Supplies"],
    HAS_INVOICE: False,
    TERMS: 1,
    CLASSES: ["Invoice"],
    FAILED_RULES: 0,
    GROSS: [500],
    FAILED: 0,
    ALERTS: 0,
    ROUTE_MISSING: True,
    MISSING: 0,
}

SHOWCASE_CASES = (
    Case("quiet", _QUIET),
    Case(
        "po-backed-without-po", {**_QUIET, INVOICE_TYPE: ["PO-backed"], HAS_PO: False}
    ),
    Case("po-backed-with-po", {**_QUIET, INVOICE_TYPE: ["PO-backed"], HAS_PO: True}),
    Case(
        "po-backed-in-a-later-section",
        {**_QUIET, INVOICE_TYPE: ["Standard", "PO-backed"], HAS_PO: False},
    ),
    Case("net-amount-fails", {**_QUIET, NET_VERDICT: "fail"}),
    Case("net-amount-not-found", {**_QUIET, NET_VERDICT: "not_found"}),
    Case("net-amount-no-summary", {**_QUIET, NET_VERDICT: None}),
    Case("vendor-not-approved", {**_QUIET, VENDOR: ["Unknown Vendor LLC"]}),
    Case(
        "vendor-one-of-two-not-approved",
        {**_QUIET, VENDOR: ["Example Print Services", "Unknown Vendor LLC"]},
    ),
    Case("vendor-none-extracted", {**_QUIET, VENDOR: []}),
    Case("vendor-a-number", {**_QUIET, VENDOR: [1234]}),
    Case("vendor-case-differs", {**_QUIET, VENDOR: ["anycompany office supplies"]}),
    Case("payment-terms-missing", {**_QUIET, HAS_INVOICE: True, TERMS: 0}),
    Case("payment-terms-present", {**_QUIET, HAS_INVOICE: True, TERMS: 2}),
    Case("bank-check", {**_QUIET, CLASSES: ["Invoice", "Bank-checks"]}),
    Case("bank-check-reviewed", {**_QUIET, REVIEWED: True, CLASSES: ["Bank-checks"]}),
    Case("failed-policy-rules", {**_QUIET, FAILED_RULES: 2}),
    Case("high-value", {**_QUIET, GROSS: [1500]}),
    Case("high-value-numeric-text", {**_QUIET, GROSS: ["1500.75"]}),
    Case("high-value-float", {**_QUIET, GROSS: [1000.5]}),
    Case("high-value-grouped-text", {**_QUIET, GROSS: ["1,500.00"]}),
    Case("high-value-at-the-limit", {**_QUIET, GROSS: [1000]}),
    Case("high-value-in-one-of-two", {**_QUIET, GROSS: [200, 2500]}),
    Case("high-value-not-a-number", {**_QUIET, GROSS: ["n/a"]}),
    Case("w2", {**_QUIET, CLASSES: ["W2"]}),
    Case("bank-check-before-w2", {**_QUIET, CLASSES: ["W2", "Bank-checks"]}),
    Case("extraction-failed", {**_QUIET, FAILED: 1}),
    Case("alerts", {**_QUIET, ALERTS: 4}),
    Case("missing-required", {**_QUIET, MISSING: 1}),
    Case(
        "several-problems-first-wins",
        {**_QUIET, NET_VERDICT: "fail", GROSS: [5000], ALERTS: 2},
    ),
    Case(
        "reviewed-but-vendor-still-wrong",
        {**_QUIET, REVIEWED: True, VENDOR: ["Unknown Vendor LLC"], ALERTS: 2},
    ),
    Case("nothing-read", {}),
)

# --- One test form per table, beside the showcase's own. -------------------------

AMOUNT = _expr("field_value", "Edge:Amount")
DUE = _expr("field_value", "Edge:DueDate")
CODES_ALL = _expr("field_value", "Edge:Code", "all")
NOTE = _expr("field_value", "Edge:Note")
VERDICT = _expr("policy_rule_verdict", "edge.rule")
PAGES = _expr("page_count")
MIXED = _expr("field_value", "Edge:Mixed")
RATE = _expr("field_value", "Edge:Rate")
CLASS = _expr("document_class")

EDGE_TABLES = (
    ParityTable(
        "range",
        _table(
            "range",
            _rule("in-range", "a", ("field_value", "Edge:Amount", "any", "[100..200)")),
        ),
        (
            Case("inside", {AMOUNT: [150]}),
            Case("low-end-closed", {AMOUNT: [100]}),
            Case("high-end-open", {AMOUNT: [200]}),
            Case("below", {AMOUNT: [99.99]}),
            Case("numeric-text", {AMOUNT: [" 120.5 "]}),
            Case("text", {AMOUNT: ["abc"]}),
            Case("boolean-is-not-a-number", {AMOUNT: [True]}),
            Case("empty", {AMOUNT: []}),
            Case("absent", {}),
        ),
    ),
    ParityTable(
        "dates",
        _table(
            "dates",
            _rule(
                "due-2024",
                "a",
                ("field_value", "Edge:DueDate", "any", '>= date("2024-01-01")'),
            ),
        ),
        (
            Case("date", {DUE: ["2024-03-01"]}),
            Case("before", {DUE: ["2023-12-31"]}),
            Case("date-time-keeps-its-date", {DUE: ["2024-01-01T00:30:00+05:00"]}),
            Case("date-time-before", {DUE: ["2023-12-31T23:59:59Z"]}),
            Case("not-a-date", {DUE: ["31/12/2024"]}),
            Case("a-number", {DUE: [20240101]}),
        ),
    ),
    ParityTable(
        "all",
        _table(
            "all",
            _rule("all-a-or-b", "a", ("field_value", "Edge:Code", "all", '"A", "B"')),
        ),
        (
            Case("every-one", {CODES_ALL: ["A", "B", "A"]}),
            Case("one-is-not", {CODES_ALL: ["A", "C"]}),
            Case("empty-list-is-not-all", {CODES_ALL: []}),
            Case("one-value-not-in-a-list", {CODES_ALL: "B"}),
            Case("absent", {}),
        ),
    ),
    ParityTable(
        "null",
        _table(
            "null",
            _rule("note-null", "a", ("field_value", "Edge:Note", "any", "null")),
            _rule(
                "verdict-not-pass",
                "b",
                ("policy_rule_verdict", "edge.rule", "any", '!= "pass"'),
            ),
        ),
        (
            Case("a-null-note", {NOTE: [None], VERDICT: "pass"}),
            Case("a-note", {NOTE: ["x"], VERDICT: "pass"}),
            Case("no-verdict-is-not-pass", {NOTE: [], VERDICT: None}),
            Case("a-fail", {NOTE: [], VERDICT: "fail"}),
            Case("a-number-is-not-pass", {NOTE: [], VERDICT: 5}),
        ),
    ),
    ParityTable(
        "negation",
        _table(
            "negation",
            _rule("not-over-five-pages", "a", ("page_count", "", "any", "not(> 5)")),
            _rule("not-a-or-b", "b", ("document_class", "", "any", 'not("A", "B")')),
        ),
        (
            Case("few-pages", {PAGES: 3, CLASS: "A"}),
            Case("many-pages", {PAGES: 9, CLASS: "A"}),
            Case("pages-as-text", {PAGES: "4", CLASS: "A"}),
            Case("unknown-pages-stay-unknown", {PAGES: None, CLASS: "A"}),
            Case("unknown-pages-other-class", {PAGES: None, CLASS: "C"}),
            Case("no-class-is-not-a-or-b", {PAGES: 9, CLASS: None}),
        ),
    ),
    ParityTable(
        "mixed",
        _table(
            "mixed",
            _rule(
                "na-or-over-ten",
                "a",
                ("field_value", "Edge:Mixed", "any", '"N/A", > 10, null'),
            ),
            _rule("reviewed-ordered", "b", ("reviewed", "", "any", "> false")),
        ),
        (
            Case("text", {MIXED: ["N/A"], REVIEWED: True}),
            Case("number", {MIXED: [11], REVIEWED: True}),
            Case("numeric-text", {MIXED: ["11"], REVIEWED: True}),
            Case("neither", {MIXED: [5, "x"], REVIEWED: True}),
            Case("booleans-are-not-ordered", {MIXED: [], REVIEWED: True}),
        ),
        # An ordering test on a boolean is unknown in both engines.
        never_matches=("reviewed-ordered",),
    ),
    ParityTable(
        "twice",
        _table(
            "twice",
            _rule(
                "between",
                "a",
                ("field_value", "Edge:Amount", "any", "> 10"),
                ("field_value", "Edge:Amount", "any", "< 20"),
            ),
        ),
        (
            Case("one-value-between", {AMOUNT: [15]}),
            Case("two-values-one-each-side", {AMOUNT: [5, 25]}),
            Case("both-over", {AMOUNT: [25, 30]}),
        ),
    ),
    ParityTable(
        "floats",
        _table(
            "floats", _rule("rate", "a", ("field_value", "Edge:Rate", "any", "= 0.1"))
        ),
        (
            Case("a-decimal", {RATE: ["0.1"]}),
            Case("a-dyadic-float", {RATE: [0.5]}),
            Case(
                "a-float-on-the-literal",
                {RATE: [0.1]},
                differs=(
                    "builtin reads the float 0.1 as its binary value, a little over "
                    "0.1; kie reads the decimal the document wrote"
                ),
                rules=("", "rate"),
            ),
        ),
    ),
)


def parity_tables() -> tuple[ParityTable, ...]:
    return (
        BUILTIN,
        ParityTable("showcase", showcase_table(), SHOWCASE_CASES),
        *EDGE_TABLES,
    )


def requests(parity: ParityTable) -> tuple[str, list[dict[str, Any]]]:
    """The model ``kie`` sends for the table, and each case's request without it."""
    model = table_model(to_decision_table(parity.table))
    return model.xml, [
        {
            "action": "evaluate",
            "modelFiles": [f"routing/{parity.name}.dmn"],
            "namespace": "",
            "modelName": "",
            "decisions": [MODEL_DECISION],
            "context": model.context(case.values),
        }
        for case in parity.cases
    ]


def recorded(parity: ParityTable) -> dict[str, Any]:
    path = RECORDED / f"{parity.name}.json"
    return loads_exact(path.read_text(encoding="utf-8")) if path.is_file() else {}


def write_requests() -> None:
    """Write each table's model and its cases' requests, keeping the responses of the
    requests that did not change; ``make -C nested/workflows golden`` answers the rest."""
    RECORDED.mkdir(parents=True, exist_ok=True)
    for parity in parity_tables():
        xml, cases = requests(parity)
        model_path = RECORDED / f"{parity.name}.dmn"
        unchanged = model_path.is_file() and model_path.read_text("utf-8") == xml
        model_path.write_text(xml, encoding="utf-8")
        before = {item["name"]: item for item in recorded(parity).get("cases", [])}
        written = []
        for case, request in zip(parity.cases, cases):
            old = before.get(case.name)
            keep = (
                unchanged
                and old is not None
                and loads_exact(dumps_exact(request)) == old["request"]
            )
            written.append(
                {
                    "name": case.name,
                    "request": request,
                    "response": old["response"] if keep else None,
                }
            )
        # Compact: the engine's golden writer lays the file out when it answers.
        text = dumps_exact({"cases": written})
        (RECORDED / f"{parity.name}.json").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_requests()
