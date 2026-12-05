# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Decision-step semantics against the DMN engine's recorded answers.

A required decision that is null never passes: a null that traces to a missing input ends
the case in ``info_not_found`` naming the item, and any other failure refers.
"""

from decimal import Decimal

import pytest

from idp_common.decision_tables.kie import KieEngine, dumps_exact, loads_exact
from idp_common.workflows.decision import evaluate_decision_step

from .conftest import RecordedEngine, golden, model

pytestmark = pytest.mark.unit


def _run(name: str, *, required, model_file="payable.dmn"):
    case = golden(name)
    engine = RecordedEngine(case["response"])
    outcome = evaluate_decision_step(
        models={"payable": model(model_file)},
        inputs=case["request"]["context"],
        decisions=case["request"].get("decisions"),
        required=required,
        model_ref="payable",
        engine=KieEngine(invoke=engine),
    )
    return outcome, engine


def test_claim_b_on_complete_pays_486_exactly():
    outcome, engine = _run("claim-b-complete", required=["Payable amount"])
    assert outcome.status == "ok"
    assert outcome.outputs["Payable amount"] == Decimal("486")
    assert isinstance(outcome.outputs["Payable amount"], Decimal)
    # The request carried the amounts as decimals, not floats.
    assert isinstance(engine.requests[0]["context"]["Billed amount"], Decimal)


def test_the_event_records_each_decision_with_its_inputs():
    outcome, _ = _run("claim-b-complete", required=["Payable amount"])
    by_name = {d["name"]: d for d in outcome.event["decisions"]}
    assert outcome.event["type"] == "decision_evaluated"
    assert by_name["After deductible"]["inputs"] == {
        "Billed amount": Decimal("640"),
        "Deductible applied": Decimal("100"),
    }
    assert by_name["After deductible"]["result"] == Decimal("540")
    assert outcome.event["outcome"] == "ok"


def test_a_missing_input_ends_in_info_not_found_naming_it():
    outcome, _ = _run("missing-billed-amount", required=["Payable amount"])
    assert outcome.status == "info_not_found"
    assert {gap["item"] for gap in outcome.missing} == {"Billed amount"}
    assert {gap["required_by"] for gap in outcome.missing} <= {
        "Deductible applied",
        "After deductible",
    }
    assert "Billed amount" in outcome.reason


def test_a_feel_error_refers_and_is_never_a_pass():
    outcome, _ = _run("feel-error", required=["Payable amount"])
    assert outcome.status == "refer"
    assert outcome.missing == []
    assert "Payable amount" in outcome.reason


def test_a_refused_model_refers_with_the_engine_code():
    outcome, _ = _run(
        "refused-java-function",
        required=["d"],
        model_file="malicious/java-function.dmn",
    )
    assert outcome.status == "refer"
    assert outcome.event["error"]["code"] == "MODEL_REFUSED"
    assert outcome.event["error"]["findings"][0]["code"] == "NON_FEEL_FUNCTION"


def test_a_required_decision_that_was_not_evaluated_refers():
    outcome, _ = _run("coverage-dental", required=["Payable amount"])
    assert outcome.status == "refer"


def test_a_table_with_several_outputs_is_returned_as_a_context():
    outcome, _ = _run("coverage-dental", required=["Coverage"])
    assert outcome.status == "ok"
    assert outcome.outputs["Coverage"] == {"sublimit": Decimal("1000"), "covered": True}
    by_name = {d["name"]: d for d in outcome.event["decisions"]}
    assert by_name["Coverage"]["matched_rules"] == ["coverage-dental-illness"]


def test_decimals_cross_the_wire_as_plain_numbers():
    text = dumps_exact({"a": Decimal("0.1"), "b": [Decimal("1E+3")], "c": 3})
    assert text == '{"a": 0.1, "b": [1000], "c": 3}'
    assert loads_exact(text)["a"] == Decimal("0.1")


def test_a_float_in_a_context_is_refused():
    with pytest.raises(TypeError, match="Decimal"):
        dumps_exact({"amount": 0.1})
