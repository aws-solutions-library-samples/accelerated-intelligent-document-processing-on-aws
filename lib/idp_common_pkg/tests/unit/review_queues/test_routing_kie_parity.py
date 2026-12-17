# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A routing table routes alike with ``engine: builtin`` and ``engine: kie``.

Each case of ``kie_parity_cases`` is evaluated by ``routing_step.evaluate_table``, the
function a run and ``testRoutingTable`` both call, once with each engine. The kie engine
answers with the real KIE engine's recorded response to the request it sends: a request
that differs from the recorded one (another model, another context) fails here, so the
recorded answers are always answers to what the client sends now. The engine's own
``GoldenResponsesTest`` re-evaluates every recorded request on each engine build.
"""

from __future__ import annotations

from typing import Any

import pytest

from idp_common.decision_tables.engine import ENGINES
from idp_common.decision_tables.kie import KieEngine, dumps_exact, loads_exact
from idp_common.review_queues.routing_step import evaluate_table

from .kie_parity_cases import (
    RECORDED,
    Case,
    ParityTable,
    parity_tables,
    recorded,
    requests,
)

pytestmark = pytest.mark.unit

TABLES = parity_tables()
CASES = [(parity, case) for parity in TABLES for case in parity.cases]
RERECORD = (
    "write the requests again and record the engine's answers: "
    "`python -m tests.unit.review_queues.kie_parity_cases` in lib/idp_common_pkg, "
    "then `make -C nested/workflows golden`"
)


class RecordedEngine:
    """The engine's recorded answer to one case, as a ``KieEngine`` invoker.

    It answers only the request recorded for that case, so what kie sends for the case
    is what the engine answered.
    """

    def __init__(self, parity: ParityTable, case_name: str) -> None:
        self.model = (RECORDED / f"{parity.name}.dmn").read_text(encoding="utf-8")
        found = [c for c in recorded(parity).get("cases", []) if c["name"] == case_name]
        assert len(found) == 1, f"{parity.name}/{case_name} is not recorded: {RERECORD}"
        self.recorded = found[0]
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(request)
        [model] = request["models"]
        assert model["xml"] == self.model, f"the model kie writes changed: {RERECORD}"
        sent = loads_exact(dumps_exact(request))
        expected = self.recorded["request"]
        for key in ("action", "decisions", "context"):
            assert sent[key] == expected[key], (
                f"the {key} kie sends changed: {RERECORD}"
            )
        assert self.recorded["response"] is not None, RERECORD
        return self.recorded["response"]


def _both(parity: ParityTable, case: Case, monkeypatch):
    engine = RecordedEngine(parity, case.name)
    monkeypatch.setitem(ENGINES, "kie", KieEngine(invoke=engine))
    table = parity.table
    builtin = evaluate_table(
        table.model_copy(update={"engine": "builtin"}), case.values
    )
    kie = evaluate_table(table.model_copy(update={"engine": "kie"}), case.values)
    return builtin, kie, engine


@pytest.mark.parametrize(
    "parity, case", CASES, ids=[f"{p.name}-{c.name}" for p, c in CASES]
)
def test_both_engines_route_the_case_alike(parity, case, monkeypatch):
    builtin, kie, engine = _both(parity, case, monkeypatch)

    # The kie answer is the engine's recorded answer to this case's request.
    assert len(engine.requests) == 1
    if case.differs:
        assert (builtin.matched_rule_id, kie.matched_rule_id) == case.rules, (
            case.differs
        )
        return
    assert kie.matched_rule_id == builtin.matched_rule_id
    assert kie.default_used == builtin.default_used
    assert kie.outputs == builtin.outputs
    assert kie.inputs_used == builtin.inputs_used


@pytest.mark.parametrize("parity", TABLES, ids=[p.name for p in TABLES])
def test_the_recorded_answers_are_for_these_cases_and_this_model(parity):
    xml, _ = requests(parity)
    assert (RECORDED / f"{parity.name}.dmn").read_text(encoding="utf-8") == xml, (
        RERECORD
    )
    names = [item["name"] for item in recorded(parity).get("cases", [])]
    assert names == [case.name for case in parity.cases], RERECORD


@pytest.mark.parametrize("parity", TABLES, ids=[p.name for p in TABLES])
def test_the_cases_reach_every_rule_and_the_default(parity):
    """Non-vacuity: each table's cases match each of its rules, and none, under builtin.

    A rule a table holds to show that it never matches is named in ``never_matches``.
    """
    matched = {
        evaluate_table(parity.table, case.values).matched_rule_id
        for case in parity.cases
    }
    rules = {rule.id for rule in parity.table.rules if rule.enabled}
    assert matched >= rules - set(parity.never_matches)
    assert not matched & set(parity.never_matches)
    assert "" in matched


def test_no_recorded_table_is_left_without_cases():
    assert {p.stem for p in RECORDED.glob("*.json")} == {p.name for p in TABLES}
    assert {p.stem for p in RECORDED.glob("*.dmn")} == {p.name for p in TABLES}
