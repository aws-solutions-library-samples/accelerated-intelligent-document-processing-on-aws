# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Decision-step semantics against the DMN engine's recorded answers.

A required decision that is null never passes: a null that traces to a missing input ends
the case in ``info_not_found`` naming the item, and any other failure refers.
"""

from decimal import Decimal

import pytest

from idp_common.decision_tables.kie import KieEngine, dumps_exact, loads_exact
from idp_common.workflows.decision import combine_items, evaluate_decision_step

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
    # Named once, though two decisions on the chain read it.
    assert [gap["item"] for gap in outcome.missing] == ["Billed amount"]
    assert outcome.missing[0]["required_by"] in {
        "Deductible applied",
        "After deductible",
    }
    assert "Billed amount" in outcome.reason
    assert outcome.event["missing"] == outcome.missing


OPTIONAL = "optional-inputs.dmn"


def test_inputs_null_by_design_still_give_an_outcome():
    outcome, _ = _run(
        "optional-inputs-complete", required=["Outcome"], model_file=OPTIONAL
    )
    assert outcome.status == "ok"
    assert outcome.outputs["Outcome"] == "pay"
    assert outcome.event["inputs_used"]["Received date"] is None
    assert outcome.event["inputs_used"]["Allowance remaining"] is None


def test_only_the_absent_input_is_named_beside_inputs_null_by_design():
    """KIE skips the decisions that need the service date. Two of them also read an
    input that is null by design (the received date, the allowance), which is not why
    they were skipped."""
    outcome, engine = _run(
        "optional-inputs-no-service-date", required=["Outcome"], model_file=OPTIONAL
    )
    assert outcome.status == "info_not_found"
    assert outcome.missing == [
        {"item": "Service date", "required_by": "Days to receipt"}
    ]
    assert outcome.reason == (
        "a value a required decision needs is missing: Service date"
    )
    # The trace says what was absent: the engine is asked once.
    assert len(engine.requests) == 1


def test_two_absent_inputs_the_outcome_needs_are_both_named():
    """Late is skipped for the filing window, not for the days to receipt it also reads,
    which were evaluated and are null by design (no received date)."""
    outcome, _ = _run(
        "optional-inputs-no-filing-window-or-status",
        required=["Outcome"],
        model_file=OPTIONAL,
    )
    assert outcome.status == "info_not_found"
    assert outcome.missing == [
        {"item": "Status", "required_by": "Outcome"},
        {"item": "Filing window", "required_by": "Late"},
    ]


def test_an_input_sent_as_null_is_named_by_the_decision_that_failed_on_it():
    """The deductible fails on a null billed amount and the decisions after it are
    skipped; one of them reads the amount too, but was not skipped for it."""
    outcome, _ = _run("null-billed-amount", required=["Payable amount"])
    assert outcome.status == "info_not_found"
    assert outcome.missing == [
        {"item": "Billed amount", "required_by": "Deductible applied"}
    ]


def test_under_an_evaluated_decision_each_null_input_is_named():
    """KIE evaluates a decision whose inputs are present, even null. The covered amount
    came out null and the trace does not say which null input it came from, so the
    allowance, null by design, is named beside the amount."""
    outcome, _ = _run(
        "optional-inputs-null-amount", required=["Outcome"], model_file=OPTIONAL
    )
    assert outcome.status == "info_not_found"
    assert [gap["item"] for gap in outcome.missing] == [
        "Amount",
        "Allowance remaining",
    ]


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


# --- a decision with forEach ---------------------------------------------------------

GAP = {"item": "Billed amount", "required_by": "Payable amount"}
MISSING = {
    "status": "info_not_found",
    "output": {},
    "reason": "no bill",
    "missing": [GAP],
}


def test_items_combine_in_order_and_no_items_pass():
    assert combine_items([]) == {
        "status": "ok",
        "output": [],
        "reason": "",
        "missing": [],
    }
    first, second = ({"status": "ok", "output": {"A": str(n)}} for n in (1, 2))
    assert combine_items([first, second]) == {
        "status": "ok",
        "output": [{"A": "1"}, {"A": "2"}],
        "reason": "",
        "missing": [],
    }


def test_an_item_missing_a_value_ends_the_step_in_info_not_found_naming_each_item():
    combined = combine_items([MISSING, {"status": "ok", "output": {"A": "1"}}, MISSING])
    assert combined["status"] == "info_not_found"
    assert combined["reason"] == "item 1 of 3: no bill; item 3 of 3: no bill"
    assert combined["missing"] == [GAP]
    assert combined["output"] == [{}, {"A": "1"}, {}]


def test_an_item_that_refers_refers_the_step_and_the_unknown_refers():
    refer = {"status": "refer", "output": {"A": None}, "reason": "A failed"}
    combined = combine_items([MISSING, refer, "not a result", {"status": "odd"}])
    assert combined["status"] == "refer"
    assert combined["reason"] == (
        "item 2 of 4: A failed; item 3 of 4: no reason given; "
        "item 4 of 4: no reason given"
    )
    # The gaps of the items that did not refer still travel with the refer.
    assert combined["missing"] == [GAP]
    assert combined["output"] == [{}, {"A": None}, {}, {}]


def test_the_engine_is_sent_the_definitions_name_not_the_models_key():
    """A workflow may key a model by any name: the engine finds the model by the
    namespace and name on its definitions element, so those are what is sent."""
    case = golden("claim-b-complete")
    engine = RecordedEngine(case["response"])
    outcome = evaluate_decision_step(
        models={"cover": model("payable.dmn")},
        inputs=case["request"]["context"],
        required=["Payable amount"],
        model_name="cover",
        model_ref="cover",
        engine=KieEngine(invoke=engine),
    )
    assert outcome.status == "ok"
    (request,) = engine.requests
    assert request["modelName"] == "payable"
    assert request["namespace"] == "urn:idp:workflows:test:payable"


def test_a_keyed_model_with_no_definitions_name_refers_naming_the_key():
    nameless = model("payable.dmn").replace(' name="payable"', "", 1)
    assert ' name="payable"' not in nameless
    engine = RecordedEngine({"ok": True})
    outcome = evaluate_decision_step(
        models={"cover": nameless},
        inputs={},
        required=["Payable amount"],
        model_name="cover",
        model_ref="cover",
        engine=KieEngine(invoke=engine),
    )
    assert outcome.status == "refer"
    assert outcome.reason == "the model cannot be identified: NO_MODEL_NAME"
    assert outcome.event["error"]["findings"] == []
    assert outcome.event["error"]["code"] == "NO_MODEL_NAME"
    assert "'cover'" in outcome.event["error"]["message"]
    assert engine.requests == []


def test_a_keyed_model_sharing_its_identity_with_another_refers_naming_both():
    xml = model("payable.dmn")
    engine = RecordedEngine({"ok": True})
    outcome = evaluate_decision_step(
        models={"payable_v1": xml, "payable_v2": xml},
        inputs={},
        required=["Payable amount"],
        model_name="payable_v1",
        model_ref="payable_v1",
        engine=KieEngine(invoke=engine),
    )
    assert outcome.status == "refer"
    assert outcome.reason == "the model cannot be identified: DUPLICATE_MODEL_NAME"
    assert outcome.event["error"]["code"] == "DUPLICATE_MODEL_NAME"
    assert outcome.event["error"]["findings"] == []
    assert "'payable_v2'" in outcome.event["error"]["message"]
    assert engine.requests == []


def test_the_duplicate_refusal_names_every_key_sharing_the_identity():
    xml = model("payable.dmn")
    outcome = evaluate_decision_step(
        models={"a": xml, "b": xml, "c": xml},
        inputs={},
        required=["Payable amount"],
        model_name="b",
        model_ref="b",
        engine=KieEngine(invoke=RecordedEngine({"ok": True})),
    )
    assert outcome.event["error"]["code"] == "DUPLICATE_MODEL_NAME"
    assert outcome.event["error"]["message"].endswith("as 'a', 'c'")
