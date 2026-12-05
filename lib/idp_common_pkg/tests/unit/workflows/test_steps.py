# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The step runner, one kind at a time, against moto tables and recorded engine answers."""

from decimal import Decimal

import boto3
import pytest
from moto import mock_aws
from pydantic import ValidationError

from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.models import RuleSet, parse_rule_set, validate_rule_set
from idp_common.workflows.policies import AccumulatorConflict, PolicyStore
from idp_common.workflows.steps import StepRunner, VerdictRefused

from .workflow_fixtures import (
    CLAIM_INPUTS,
    GoldenEngine,
    claim_definition,
    emitted,
    make_table,
    policy,
    recorded_metrics,
    rule_set,
)

pytestmark = pytest.mark.unit

WHO = {"kind": "user", "id": "sub-admin"}


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb")
        cases = CaseStore(make_table(resource, "cases", gsi=True))
        definitions = DefinitionStore(make_table(resource, "workflows"))
        policies = PolicyStore(make_table(resource, "policies"))
        for kind, document in (
            ("ruleSet", rule_set()),
            ("workflow", claim_definition()),
        ):
            draft = definitions.put_draft(kind, document, author=WHO)
            definitions.approve(
                kind,
                document["id"],
                1,
                approver=WHO,
                expected_updated_at=draft["updatedAt"],
            )
        policies.put_policy(policy(), by=WHO)
        engine = GoldenEngine()
        runner = StepRunner(cases, definitions, policies, engine.engine())
        yield runner, engine


def _case(runner, rule_set_bound=True):
    case, _ = runner.cases.start_case(
        workflow={"id": "claim", "revision": 1},
        rule_set=None,
        inputs=dict(CLAIM_INPUTS),
        identifiers={},
        started_by=WHO,
    )
    if rule_set_bound:
        runner.cases.update_meta(case["caseId"], ruleSet={"id": "hpm", "revision": 1})
    return case["caseId"]


def _step(runner, case_id, kind, step, args, step_id="s", **extra):
    context = fold(runner.cases.events(case_id))
    return runner.run(
        {
            "caseId": case_id,
            "stepId": step_id,
            "kind": kind,
            "step": step,
            "args": args,
            "context": extra.pop("context", context),
            **extra,
        }
    )


def _types(runner, case_id):
    return [e["type"] for e in runner.cases.events(case_id)]


def _read_totals(runner, case_id):
    return _step(
        runner,
        case_id,
        "lookup",
        {"service": "accumulator"},
        {"policyNumber": "HPM-1", "on": "2026-03-04"},
        step_id="totals",
    )


# --- rule set accumulators ----------------------------------------------------------


def test_an_accumulator_must_name_a_money_term():
    data = rule_set()
    data["accumulators"]["wait"] = {"term": "reimbursement_rate"}
    data["accumulators"]["ghost"] = {"term": "no_such_term"}
    problems = validate_rule_set(RuleSet.model_validate(data))
    assert any("'wait'" in p and "percent" in p for p in problems)
    assert any("'ghost'" in p and "not a term" in p for p in problems)
    assert parse_rule_set(rule_set()).accumulators["limit"].term == "annual_limit"
    data = rule_set()
    data["accumulators"] = {"Bad-Name": {"term": "annual_limit"}}
    with pytest.raises(ValidationError):
        RuleSet.model_validate(data)


# --- lookups -------------------------------------------------------------------------


def test_a_policy_lookup_resolves_terms_and_binds_the_case_to_its_rule_set(world):
    runner, _ = world
    case_id = _case(runner, rule_set_bound=False)
    out = _step(
        runner, case_id, "lookup", {"service": "policy"}, {"policyNumber": "HPM-1"}
    )
    assert out["status"] == "ok"
    assert out["output"]["ruleSet"] == {"id": "hpm", "revision": 1}
    assert out["output"]["terms"] == {
        "deductible_annual": "250.00",  # the declaration overrides the term
        "annual_limit": "15000.00",
        "reimbursement_rate": "90",
    }
    assert out["output"]["policyNumber"] == "HPM-1"
    assert runner.cases.get_case(case_id)["ruleSet"] == {"id": "hpm", "revision": 1}
    assert fold(runner.cases.events(case_id))["ruleSet"] == {"id": "hpm", "revision": 1}


def test_a_policy_lookup_without_a_number_is_information_not_found(world):
    runner, _ = world
    out = _step(runner, _case(runner), "lookup", {"service": "policy"}, {}, step_id="p")
    assert out["status"] == "info_not_found"
    assert out["missing"] == [{"item": "policyNumber", "required_by": "p"}]


def test_an_unknown_policy_is_not_found_and_recorded(world):
    runner, _ = world
    case_id = _case(runner)
    out = _step(runner, case_id, "lookup", {"service": "policy"}, {"policyNumber": "X"})
    assert out["status"] == "not_found"
    assert _types(runner, case_id)[-1] == "lookup_result"


def test_a_policy_on_another_rule_set_than_the_case_refers(world):
    runner, _ = world
    case_id = _case(runner)
    runner.cases.update_meta(case_id, ruleSet={"id": "hpm", "revision": 9})
    out = _step(
        runner, case_id, "lookup", {"service": "policy"}, {"policyNumber": "HPM-1"}
    )
    assert out["status"] == "refer" and "bound to rule set" in out["reason"]


def test_a_policy_whose_rule_set_is_not_approved_refers(world):
    runner, _ = world
    runner.policies.put_policy(
        policy(policyNumber="HPM-2", ruleSet={"id": "nope"}), by=WHO
    )
    out = _step(
        runner,
        _case(runner, False),
        "lookup",
        {"service": "policy"},
        {"policyNumber": "HPM-2"},
    )
    assert out["status"] == "refer" and "does not exist" in out["reason"]


def test_an_accumulator_lookup_reports_plan_used_and_remaining_as_decimal_text(world):
    runner, _ = world
    case_id = _case(runner)
    out = _read_totals(runner, case_id)
    assert out == {
        "status": "ok",
        "output": {
            "periodStart": "2026-01-01",
            "accumulators": {
                "deductible": {"plan": "250.00", "used": "0", "remaining": "250.00"},
                "limit": {"plan": "15000.00", "used": "0", "remaining": "15000.00"},
            },
        },
    }


def test_a_case_with_no_rule_set_reads_no_accumulators(world):
    runner, _ = world
    out = _read_totals(runner, _case(runner, rule_set_bound=False))
    assert out["output"]["accumulators"] == {}


# --- accumulate ----------------------------------------------------------------------


def test_deltas_from_a_decision_are_applied_and_zero_ones_skipped(world):
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    out = _step(
        runner,
        case_id,
        "accumulate",
        {},
        {"deductible": "100", "limit": 486, "wellness": "0"},
        step_id="apply",
    )
    assert out["status"] == "ok" and out["output"]["applied"] is True
    assert out["output"]["accumulators"]["limit"] == {
        "plan": "15000.00",
        "used": "486",
        "remaining": "14514.00",
    }
    event = runner.cases.events(case_id)[-1]
    assert event["type"] == "accumulator_applied"
    assert event["output"]["deltas"] == {
        "deductible": "100",
        "limit": "486",
        "wellness": "0",
    }
    # Applying again (a retried invoke) changes nothing.
    again = _step(
        runner, case_id, "accumulate", {}, {"deductible": "100", "limit": "486"}
    )
    assert again["status"] == "ok" and again["output"]["applied"] is False
    read = runner.policies.read("HPM-1", "2026-03-04", ["deductible", "limit"])
    assert read["values"] == {"deductible": "100", "limit": "486"}
    assert read["versions"] == {"deductible": 1, "limit": 1}


def test_a_zero_delta_does_not_bump_a_version(world):
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    out = _step(runner, case_id, "accumulate", {}, {"deductible": "0", "limit": "10"})
    assert out["status"] == "ok"
    read = runner.policies.read("HPM-1", "2026-03-04", ["deductible", "limit"])
    assert read["versions"] == {"deductible": 0, "limit": 1}
    assert out["output"]["accumulators"]["deductible"]["used"] == "0"


@pytest.mark.parametrize(
    ("deltas", "needle"),
    [
        ({"limit": 1.5}, "binary floating-point"),
        ({"limit": "a lot"}, "not a decimal amount"),
        ({"dental": "12"}, "no accumulator named dental"),
    ],
)
def test_a_bad_delta_refers(world, deltas, needle):
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    out = _step(runner, case_id, "accumulate", {}, deltas)
    assert out["status"] == "refer" and needle in out["reason"]


def test_an_integral_float_and_an_undeclared_zero_are_accepted(world):
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    out = _step(runner, case_id, "accumulate", {}, {"limit": 10.0, "dental": 0})
    assert out["status"] == "ok"


def test_accumulating_needs_a_prior_read_and_refers_on_stale_totals(world):
    runner, _ = world
    case_id = _case(runner)
    out = _step(runner, case_id, "accumulate", {}, {"limit": "1"})
    assert out["status"] == "refer" and "no accumulator lookup" in out["reason"]

    _read_totals(runner, case_id)
    other = _case(runner)
    _read_totals(runner, other)
    assert _step(runner, other, "accumulate", {}, {"limit": "5"})["status"] == "ok"
    runner.metrics, lines = recorded_metrics()
    stale = _step(runner, case_id, "accumulate", {}, {"limit": "1"})
    assert stale["status"] == "refer" and "stale" in stale["reason"]
    # The refusal is in the case history, not only in the routed result.
    last = runner.cases.events(case_id)[-1]
    assert last["type"] == "error"
    assert last["output"]["code"] == "StepRefused"
    assert "stale" in last["output"]["message"]
    # Counted like every other error event.
    assert (
        "StepErrors",
        {"WorkflowId": "claim", "StepKind": "accumulate", "ErrorCode": "StepRefused"},
        1,
    ) in emitted(lines)


def test_two_conflicts_refer(world, monkeypatch):
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    calls = []

    def conflict(*args, **kwargs):
        calls.append(1)
        raise AccumulatorConflict("changed")

    monkeypatch.setattr(runner.policies, "apply", conflict)
    out = _step(runner, case_id, "accumulate", {}, {"limit": "1"})
    assert out["status"] == "refer" and len(calls) == 2


# --- decisions -----------------------------------------------------------------------


def test_a_decision_records_its_evaluation_and_returns_decimal_text(world):
    runner, engine = world
    case_id = _case(runner)
    step = {
        "model": "ruleset:claim-assessment",
        "decisions": ["Payable amount"],
        "required": ["Payable amount"],
    }
    out = _step(
        runner,
        case_id,
        "decision",
        step,
        {
            "Billed amount": "640",
            "Deductible remaining": "100.00",
            "Reimbursement rate": 90,
            "Limit remaining": "15000",
        },
        step_id="assess",
    )
    assert out["status"] == "ok" and out["output"]["Payable amount"] == "486"
    assert engine.requests[-1]["modelName"] == "claim-assessment"
    assert engine.requests[-1]["context"]["Billed amount"] == Decimal("640")
    event = runner.cases.events(case_id)[-1]
    assert event["type"] == "decision_evaluated" and event["output"]["outcome"] == "ok"
    assert (
        fold(runner.cases.events(case_id))["decisions"]["assess"]["Payable amount"]
        == "486"
    )


def test_a_refused_model_and_a_missing_rule_set_refer_with_an_event(world):
    runner, engine = world
    engine.by_decisions[("Payable amount",)] = "refused-java-function"
    case_id = _case(runner)
    step = {"model": "ruleset:claim-assessment", "decisions": ["Payable amount"]}
    out = _step(runner, case_id, "decision", step, {}, step_id="assess")
    assert out["status"] == "refer" and "MODEL_REFUSED" in out["reason"]

    unbound = _case(runner, rule_set_bound=False)
    out = _step(runner, unbound, "decision", step, {}, step_id="assess")
    assert out["status"] == "refer" and "no rule set" in out["reason"]
    event = runner.cases.events(unbound)[-1]
    assert (
        event["type"] == "decision_evaluated" and event["output"]["outcome"] == "refer"
    )


def test_a_workflow_model_is_read_from_the_case_revision(world):
    runner, engine = world
    out = _step(runner, _case(runner), "decision", {"model": "payable"}, {})
    assert out["status"] == "refer" and "no model 'payable'" in out["reason"]
    assert engine.requests == []


def test_a_float_with_a_fraction_in_decision_inputs_refers(world):
    runner, engine = world
    step = {"model": "ruleset:claim-assessment", "decisions": ["Payable amount"]}
    out = _step(runner, _case(runner), "decision", step, {"Billed amount": 640.5})
    assert out["status"] == "refer" and "binary floating-point" in out["reason"]
    assert engine.requests == []


# --- verdicts, errors, exports ---------------------------------------------------------


def test_a_verdict_closes_the_case_once(world):
    runner, _ = world
    case_id = _case(runner)
    step = {"verdict": "approve", "label": "Approve"}
    out = _step(
        runner, case_id, "verdict", step, {"amount": "486", "reasons": "Covered"}
    )
    assert out["output"]["amount"] == {"value": "486", "currency": "USD"}
    assert out["output"]["reasons"] == [{"text": "Covered"}]
    case = runner.cases.get_case(case_id)
    assert case["status"] == "closed" and case["verdict"]["verdict"] == "approve"
    again = _step(runner, case_id, "refer", {}, {"reason": "late"})
    assert again["output"]["verdict"] == "approve"
    assert _types(runner, case_id).count("verdict") == 1


def test_a_verdict_amount_that_is_a_binary_float_is_raised_not_written(world):
    runner, _ = world
    case_id = _case(runner)
    with pytest.raises(VerdictRefused, match="binary floating-point"):
        _step(runner, case_id, "verdict", {"verdict": "approve"}, {"amount": 0.1})
    assert "verdict" not in _types(runner, case_id)


def test_the_built_in_verdicts_carry_the_reason_and_the_missing_items(world):
    runner, _ = world
    case_id = _case(runner)
    out = _step(
        runner,
        case_id,
        "info_not_found",
        {},
        {"reason": "no date", "missing": [{"item": "date", "required_by": "Eligible"}]},
        step_id="",
    )
    assert out["output"]["verdict"] == "info_not_found"
    assert out["output"]["missing"] == [{"item": "date", "required_by": "Eligible"}]


def test_an_error_is_recorded_from_the_lambda_cause(world):
    runner, _ = world
    case_id = _case(runner)
    out = _step(
        runner,
        case_id,
        "error",
        {"type": "decision"},
        {
            "error": {
                "Error": "RuntimeError",
                "Cause": '{"errorType": "RuntimeError", "errorMessage": "boom"}',
            }
        },
        step_id="assess",
    )
    assert out == {
        "status": "refer",
        "output": {},
        "reason": "step assess failed (RuntimeError)",
    }
    event = runner.cases.events(case_id)[-1]
    assert (event["type"], event["output"]["code"], event["output"]["message"]) == (
        "error",
        "RuntimeError",
        "boom",
    )


def test_exports_are_recorded_and_a_branch_records_only_its_own_keys(world):
    runner, _ = world
    case_id = _case(runner)
    context = fold(runner.cases.events(case_id))
    context.update({"mine": {"x": 1.25}, "sibling": "not mine"})
    _step(
        runner,
        case_id,
        "error",
        {},
        {},
        context=context,
        exportKeys=["mine", "absent"],
    )
    (exported,) = [
        e for e in runner.cases.events(case_id) if e["type"] == "context_exported"
    ]
    assert exported["output"]["values"] == {"mine": {"x": Decimal("1.25")}}
    assert "sibling" not in fold(runner.cases.events(case_id))


def test_a_failed_execution_marks_its_open_case_failed(world):
    runner, _ = world
    case_id = _case(runner)
    assert runner.execution_ended({"name": case_id, "status": "TIMED_OUT"}) == case_id
    case = runner.cases.get_case(case_id)
    assert case["status"] == "failed"
    assert runner.cases.events(case_id)[-1]["output"]["code"] == "ExecutionTimedOut"
    assert runner.execution_ended({"name": case_id, "status": "FAILED"}) is None
    assert runner.execution_ended({"name": "c-missing", "status": "FAILED"}) is None
