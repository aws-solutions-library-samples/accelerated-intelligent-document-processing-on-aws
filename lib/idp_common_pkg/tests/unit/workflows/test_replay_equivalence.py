# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Replaying the case store gives the execution's context, step by step.

A claim workflow is approved through the API (with a stub Step Functions client), a case
is started, and the state machine the compiler produced is run by ``asl_sim.Machine``,
whose Task states call the real ``StepRunner`` against moto tables and an engine that
answers with the DMN engine's recorded responses. At every Lambda-backed state the test
compares the fold of the case's events (as ``getCaseState`` computes it) with the
``$context`` the state machine passed in.

What this proves: the compiled data flow, the export recording and the fold agree, for
this definition, under the JSONata semantics ``asl_sim`` implements. What it does not
prove: that Step Functions evaluates the same JSONata text the same way. That is
exercised only by a deployed stack (``nested/workflows/scripts/e2e_live.py``).
"""

import json
from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.steps import StepRunner, _comparable

from .asl_sim import Machine
from .workflow_fixtures import (
    ARN_PREFIX,
    CLAIM_INPUTS,
    HOLD_NEEDS,
    STEP_FUNCTION_ARN,
    GoldenEngine,
    LineEngine,
    StubStepFunctions,
    claim_definition,
    for_each_definition,
    hold_definition,
    make_table,
    parameters_rule_set,
    policy,
    record_rule_set_definition,
    rule_set,
)

pytestmark = pytest.mark.unit

ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb")
        cases = CaseStore(make_table(resource, "cases", gsi=True))
        definitions = DefinitionStore(make_table(resource, "workflows"))
        policies = PolicyStore(make_table(resource, "policies"))
        sfn = StubStepFunctions()
        api = wf.Api(
            cases=cases,
            definitions=definitions,
            policies=policies,
            state_machines=StateMachines(
                client=sfn,
                stack_name="idp",
                arn_prefix=ARN_PREFIX,
                role_arn="arn:aws-test:iam::111122223333:role/wf",
                step_function_arn=STEP_FUNCTION_ARN,
            ),
            engine=GoldenEngine().engine(),
        )
        engine = GoldenEngine()
        runner = StepRunner(cases, definitions, policies, engine.engine())
        yield api, sfn, runner, engine


def _setup(api, definition=None, record=None):
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    api.call(ADMIN, "approveRevision", {"ruleSetId": "hpm", "revision": 1})
    api.policies.put_policy(record or policy(), by={"kind": "user", "id": "x"})
    api.call(
        AUTHOR, "putWorkflowDraft", {"definition": definition or claim_definition()}
    )
    approved = api.call(
        ADMIN, "approveRevision", {"workflowId": "claim", "revision": 1}
    )
    return approved


def _run(api, sfn, runner, inputs=None):
    started = api.call(
        AUTHOR, "startCase", {"workflowId": "claim", "inputs": inputs or CLAIM_INPUTS}
    )
    execution = sfn.executions[-1]
    asl = json.loads(sfn.machines[execution["stateMachineArn"]]["definition"])
    checks: list[str] = []

    def invoke(resource, arguments):
        assert resource == STEP_FUNCTION_ARN
        case_id = arguments["caseId"]
        before = len(api.cases.events(case_id))
        result = runner.run(arguments)
        events = api.cases.events(case_id)
        new = events[before:]
        # The step's first own event: everything before it is the state it started from.
        own = next(
            (e for e in new if e["type"] != "context_exported"),
            new[-1] if new else None,
        )
        at = own["seq"] - 1 if own else events[-1]["seq"]
        replayed = fold(events, at_seq=at)
        context = arguments["context"]
        keys = arguments.get("exportKeys")
        names = (
            [k for k in keys if k in context]
            if keys is not None
            else sorted(set(context) | set(replayed))
        )
        for name in names:
            assert _comparable(replayed.get(name)) == _comparable(context.get(name)), (
                f"{arguments['kind']} {arguments['stepId']}: replay differs on {name}"
            )
        checks.append(f"{arguments['kind']}:{arguments['stepId']}")
        return result

    machine = Machine(asl, invoke)
    output = machine.run(json.loads(execution["input"]))
    return started, output, machine, checks


def test_the_fold_equals_the_execution_context_at_every_step(world):
    api, sfn, runner, engine = world
    approved = _setup(api)
    assert approved["status"] == "approved" and approved["stateMachineArn"]
    started, output, machine, checks = _run(api, sfn, runner)

    assert checks == [
        "lookup:policy",
        "lookup:totals",
        "decision:cover",
        "decision:assess",
        "accumulate:apply",
        "verdict:approve",
    ]
    assert output["status"] == "ok"
    verdict = output["output"]
    assert verdict["verdict"] == "approve"
    assert verdict["amount"] == {"value": "486", "currency": "USD"}
    assert verdict["ruleSet"] == "hpm@1" and verdict["workflow"] == "claim@1"

    case = api.call(AUTHOR, "getCase", {"caseId": started["caseId"]})
    assert case["status"] == "closed"
    assert case["ruleSet"] == {"id": "hpm", "revision": 1}
    assert case["verdict"]["amount"]["value"] == "486"
    assert case["executionArn"].endswith(":" + started["caseId"])

    # The engine read the plan the policy's declaration overrides (250, not 100).
    payable_request = engine.requests[-1]
    assert payable_request["context"]["Deductible remaining"] == Decimal("250")
    assert payable_request["context"]["Reimbursement rate"] == Decimal("90")

    # The final fold carries every export and runtime write the execution made.
    state = api.call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})
    context = state["context"]
    assert context["routed"] is True
    assert context["payable"] == "486"
    assert context["coverage"] == {"sublimit": "1000", "covered": True}
    assert context["accumulators"]["deductible"] == {
        "plan": "250.00",
        "used": "100",
        "remaining": "150.00",
    }
    assert context["decisions"]["assess"]["Payable amount"] == "486"
    types = [e["type"] for e in state["events"]]
    exported = [
        e["output"]["values"]
        for e in state["events"]
        if e["type"] == "context_exported"
    ]
    assert sorted(k for values in exported for k in values) == [
        "coverage",
        "payable",
        "policy",
        "routed",
        "totals",
    ]
    # An export is recorded by the next top-level Lambda-backed step (recordedBy),
    # under the last step whose result or export was applied before it (stepId).
    # Exports with no such step between them (here the policy lookup, the fork's
    # branches, whose steps record only their own keys, and the switch) land in one
    # event under the last of them, as the design documents.
    attributed = [
        (e["stepId"], e["output"]["recordedBy"], sorted(e["output"]["values"]))
        for e in state["events"]
        if e["type"] == "context_exported"
    ]
    assert attributed == [
        ("route", "assess", ["coverage", "policy", "routed", "totals"]),
        ("assess", "apply", ["payable"]),
    ]
    assert "lookup_result" in types and "accumulator_applied" in types
    assert types[-1] == "verdict"

    # The totals were written, and the zero delta for an undeclared name was ignored.
    totals = api.policies.read("HPM-1", "2026-03-04", ["deductible", "limit"])
    assert totals["values"] == {"deductible": "100", "limit": "486"}
    applied = next(e for e in state["events"] if e["type"] == "accumulator_applied")
    assert applied["output"]["deltas"]["wellness"] == "0"


def test_a_decision_reads_the_parameters_the_policy_lookup_resolved(world):
    """``'Parameters': $context.policy.terms`` reaches the engine as FEEL numbers, the
    looked-up deductible is both the parameter and the accumulator's plan, and the
    lookup_result event records what applied. The fold equals the context throughout."""
    api, sfn, runner, engine = world
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": parameters_rule_set()})
    approved = api.call(
        ADMIN, "approveRevision", {"ruleSetId": "hpm-params", "revision": 1}
    )
    assert approved["status"] == "approved"
    record = policy(ruleSet={"id": "hpm-params", "revision": 1})
    definition = claim_definition()
    definition["steps"][3]["inputs"] = (
        "{% {'Billed amount': $input.billed, 'Deductible remaining': "
        "$context.totals.deductible.remaining, 'Reimbursement rate': "
        "$context.policy.terms.reimbursement_rate, 'Limit remaining': "
        "$context.totals.limit.remaining, 'Parameters': $context.policy.terms} %}"
    )
    api.policies.put_policy(record, by={"kind": "user", "id": "x"})
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    api.call(ADMIN, "approveRevision", {"workflowId": "claim", "revision": 1})
    started, output, _, checks = _run(api, sfn, runner)
    assert checks[0] == "lookup:policy" and checks[-1] == "verdict:approve"
    assert output["output"]["amount"] == {"value": "486", "currency": "USD"}

    parameters = {
        "deductible_annual": Decimal("250.00"),
        "annual_limit": Decimal("15000.00"),
        "reimbursement_rate": Decimal("90"),
        "large_claim_review_over": Decimal("5000.00"),
        "filing_window_days": 90,
    }
    payable_request = engine.requests[-1]
    assert payable_request["context"]["Parameters"] == parameters
    assert payable_request["context"]["Deductible remaining"] == Decimal("250")

    state = api.call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})
    events = state["events"]
    lookup = next(e for e in events if e["type"] == "lookup_result")
    assert lookup["output"]["parameters"]["deductible_annual"] == {
        "value": "250.00",
        "source": "lookup",
        "field": "declarations.deductible_annual",
    }
    assert lookup["output"]["parameters"]["large_claim_review_over"]["source"] == (
        "owner"
    )
    assert "days_since_treatment" not in lookup["output"]["parameters"]
    assess = next(
        e
        for e in events
        if e["type"] == "decision_evaluated" and e["stepId"] == "assess"
    )
    assert assess["inputsUsed"]["Parameters"] == parameters
    assert state["context"]["policy"]["terms"]["deductible_annual"] == "250.00"
    assert state["context"]["accumulators"]["deductible"]["plan"] == "250.00"


def test_a_missing_value_in_a_branch_ends_the_case_in_info_not_found(world):
    api, sfn, runner, engine = world
    engine.by_decisions[("Coverage",)] = "missing-billed-amount"
    definition = claim_definition()
    definition["steps"][1]["branches"][1]["steps"][0].update(
        {"decisions": ["Payable amount"], "required": ["Payable amount"]}
    )
    engine.by_decisions[("Payable amount",)] = "missing-billed-amount"
    _setup(api, definition)
    started, output, machine, checks = _run(api, sfn, runner)
    assert "cover.route" in machine.visited and "gather.b1.infonf" in machine.visited
    assert output["output"]["verdict"] == "info_not_found"
    assert {m["item"] for m in output["output"]["missing"]} == {"Billed amount"}
    assert checks[-1] == "info_not_found:"
    case = api.cases.get_case(started["caseId"])
    assert case["status"] == "closed" and case["verdict"]["verdict"] == "info_not_found"
    assert case["verdict"]["missing"] == output["output"]["missing"]


def test_a_verdict_step_names_what_is_missing_wherever_the_verdict_is_read(world):
    """The hold's ``missing`` expression reads the case's inputs. The fold equals the
    context at every step, and the execution's verdict, the replayed one, ``getCase``
    and ``listCases`` name the same items."""
    api, sfn, runner, _ = world
    _setup(api, hold_definition())
    started, output, machine, checks = _run(
        api, sfn, runner, {**CLAIM_INPUTS, "needs": HOLD_NEEDS}
    )
    assert checks[-1] == "verdict:hold" and "assess" not in machine.visited
    missing = [
        {"item": "itemised invoice", "required_by": "hold"},
        {"item": "referral letter", "required_by": "Coverage"},
    ]
    assert output["output"]["verdict"] == "hold"
    assert output["output"]["missing"] == missing
    case_id = started["caseId"]
    state = api.call(AUTHOR, "getCaseState", {"caseId": case_id})
    assert state["context"]["verdict"]["missing"] == missing
    case = api.call(AUTHOR, "getCase", {"caseId": case_id})
    assert case["verdict"]["missing"] == missing
    (listed,) = api.call(AUTHOR, "listCases", {"workflowId": "claim"})["items"]
    assert listed["verdict"]["missing"] == missing


def test_an_unknown_policy_ends_in_info_not_found_and_a_crash_refers(world):
    api, sfn, runner, engine = world
    _setup(api)
    _, output, machine, _ = _run(
        api, sfn, runner, {**CLAIM_INPUTS, "policy_number": "NOPE"}
    )
    assert output["output"]["verdict"] == "info_not_found"
    assert "InfoNotFound" in machine.visited

    engine.fail_with = RuntimeError("engine unavailable")
    started, output, machine, checks = _run(api, sfn, runner)
    assert "cover.error" in machine.visited and "gather.error" not in machine.visited
    assert output["output"]["verdict"] == "refer"
    events = api.cases.events(started["caseId"])
    errors = [e for e in events if e["type"] == "error"]
    assert errors and errors[0]["stepId"] == "cover"
    assert errors[0]["output"]["code"] == "RuntimeError"


def test_a_record_lookup_replays_and_a_missing_record_takes_its_on_not_found(world):
    """A record lookup's export is in the fold like any step's, its lookup_result names
    the file and the version it read, and a missing record goes to onNotFound."""
    api, sfn, runner, _ = world
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket="idp-input")
    s3.put_bucket_versioning(
        Bucket="idp-input", VersioningConfiguration={"Status": "Enabled"}
    )
    version = s3.put_object(
        Bucket="idp-input",
        Key="workflow-records/clinics/c-17.json",
        Body=b'{"name": "Northside Clinic", "inNetwork": true, "copay": 12.5}',
    )["VersionId"]
    runner.s3, runner.input_bucket = s3, "idp-input"
    definition = claim_definition()
    definition["steps"].insert(
        1,
        {
            "id": "clinic",
            "type": "lookup",
            "service": "record",
            "prefix": "workflow-records/clinics/",
            "args": "{% {'id': $input.clinic_id} %}",
            "onNotFound": "decline",
            "export": {"as": "{% $merge([$context, {'clinic': $output}]) %}"},
        },
    )
    _setup(api, definition)
    started, output, _, checks = _run(
        api, sfn, runner, {**CLAIM_INPUTS, "clinic_id": "c-17"}
    )
    assert checks[:2] == ["lookup:policy", "lookup:clinic"]
    assert output["output"]["verdict"] == "approve"
    state = api.call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})
    assert state["context"]["clinic"] == {
        "name": "Northside Clinic",
        "inNetwork": True,
        "copay": "12.5",
    }
    (read,) = [
        e
        for e in state["events"]
        if e["type"] == "lookup_result" and e["stepId"] == "clinic"
    ]
    assert read["output"] == {
        "service": "record",
        "found": True,
        "key": "workflow-records/clinics/c-17.json",
        "versionId": version,
    }

    _, output, machine, _ = _run(
        api, sfn, runner, {**CLAIM_INPUTS, "clinic_id": "c-99"}
    )
    assert "clinic.route" in machine.visited and "decline" in machine.visited
    assert output["output"]["verdict"] == "decline"


def test_a_record_that_names_the_rule_set_binds_it_and_replays(world):
    """A record lookup whose record names the rule set binds the case to it, as a policy
    lookup does, with no policy lookup at all: a decision then reads the rule set's model
    with the record's terms. The fold equals the context at every step, ruleSet
    included."""
    api, sfn, runner, engine = world
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket="idp-input")
    s3.put_object(
        Bucket="idp-input",
        Key="workflow-records/clinics/c-17.json",
        Body=json.dumps(
            {
                "name": "Northside Clinic",
                "ruleSet": {"id": "hpm"},
                "declarations": {"deductible_annual": "300.00"},
            }
        ).encode(),
    )
    runner.s3, runner.input_bucket = s3, "idp-input"
    _setup(api, record_rule_set_definition())
    started, output, _, checks = _run(
        api, sfn, runner, {**CLAIM_INPUTS, "clinic_id": "c-17"}
    )
    assert checks == ["lookup:clinic", "decision:cover", "verdict:approve"]
    assert output["output"]["verdict"] == "approve"
    assert output["output"]["ruleSet"] == "hpm@1"
    assert engine.requests[-1]["context"]["Parameters"] == {
        "deductible_annual": Decimal("300.00"),
        "annual_limit": Decimal("15000.00"),
        "reimbursement_rate": Decimal("90"),
    }
    case = api.call(AUTHOR, "getCase", {"caseId": started["caseId"]})
    assert case["ruleSet"] == {"id": "hpm", "revision": 1}
    state = api.call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})
    assert state["context"]["ruleSet"] == {"id": "hpm", "revision": 1}
    assert state["context"]["clinic"]["terms"]["deductible_annual"] == "300.00"


# --- a decision with forEach ---------------------------------------------------------

LINES = [{"billed": "640"}, {"billed": "200"}, {"billed": "1000"}]


def _lines_run(world, lines=LINES, **engine):
    """Run ``for_each_definition`` on ``lines`` with ``LineEngine``; the case's state.

    The replay check alone would not see a fold that gets ``decisions`` wrong: the next
    step records any difference as an export, which repairs the fold. The runtime
    writes ``decisions``, so no export may carry it."""
    api, sfn, runner, _ = world
    runner.engine = LineEngine(**engine).engine()
    _setup(api, for_each_definition())
    inputs = dict(CLAIM_INPUTS) if lines is None else {**CLAIM_INPUTS, "lines": lines}
    started, output, machine, checks = _run(api, sfn, runner, inputs)
    state = api.call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})
    exported = [
        e["output"]["values"]
        for e in state["events"]
        if e["type"] == "context_exported"
    ]
    assert not [values for values in exported if "decisions" in values]
    return output["output"], machine, checks, state


def _line_events(state):
    return [
        e
        for e in state["events"]
        if e["type"] == "decision_evaluated" and e["stepId"] == "lines"
    ]


def test_a_decision_with_for_each_evaluates_each_item_and_replays_at_every_step(world):
    verdict, _, checks, state = _lines_run(world)
    assert checks == [
        "lookup:policy",
        "lookup:totals",
        "decision:cover",
        "decision_item:lines",
        "decision_item:lines",
        "decision_item:lines",
        "decision:lines",
        "decision:assess",
        "accumulate:apply",
        "verdict:approve",
    ]
    assert verdict["verdict"] == "approve"
    # The deductible left is 250: 640 pays 351, 200 nothing, 1000 pays 675.
    context = state["context"]
    payable = [o["Payable amount"] for o in context["decisions"]["lines"]]
    assert payable == ["351", "0", "675"]
    assert context["linePayable"] == payable
    events = _line_events(state)
    # Each item's evaluation, with its position and inputs, then the step's list.
    assert [e["output"].get("item") for e in events] == [0, 1, 2, None]
    assert [e["inputsUsed"]["Billed amount"] for e in events[:3]] == [640, 200, 1000]
    assert events[-1]["output"]["outputs"] == context["decisions"]["lines"]
    assert events[-1]["output"]["outcome"] == "ok"
    assert [e["summary"] for e in events] == [
        "Item 1: Evaluated Payable amount",
        "Item 2: Evaluated Payable amount",
        "Item 3: Evaluated Payable amount",
        "Evaluated Payable amount for 3 items",
    ]
    started = [e for e in state["events"] if e["type"] == "step_started"]
    assert [e["stepId"] for e in started].count("lines") == 1
    # The exports before the Map are recorded by its join, under the step before it;
    # the step's export is recorded by the next step.
    attributed = [
        (e["stepId"], e["output"]["recordedBy"], sorted(e["output"]["values"]))
        for e in state["events"]
        if e["type"] == "context_exported"
    ]
    assert attributed == [
        ("route", "lines", ["coverage", "policy", "routed", "totals"]),
        ("lines", "assess", ["linePayable"]),
        ("assess", "apply", ["payable"]),
    ]


@pytest.mark.parametrize(
    ("lines", "count", "summary"),
    [
        ([], 0, "Evaluated Payable amount for 0 items"),
        (None, 0, "Evaluated Payable amount for 0 items"),
        ({"billed": "640"}, 1, "Evaluated Payable amount for 1 item"),
    ],
    ids=["empty", "absent", "one-value"],
)
def test_no_list_is_no_items_and_one_value_is_one_item(world, lines, count, summary):
    """JSONata gives a missing list as nothing and a list of one as the item itself."""
    verdict, machine, checks, state = _lines_run(world, lines)
    assert checks.count("decision_item:lines") == count
    assert "decision:lines" in checks and verdict["verdict"] == "approve"
    listed = state["context"]["decisions"]["lines"]
    assert isinstance(listed, list) and len(listed) == count
    assert _line_events(state)[-1]["summary"] == summary
    assert ("linePayable" in state["context"]) is bool(count)


def test_one_item_that_refers_refers_the_step_after_every_item_is_evaluated(world):
    lines = [{"billed": "640"}, {"billed": "six hundred"}, {"billed": "1000"}]
    verdict, machine, checks, state = _lines_run(world, lines)
    assert checks.count("decision_item:lines") == 3
    assert "lines.route" in machine.visited and "assess" not in machine.visited
    assert verdict["verdict"] == "refer"
    (reason,) = verdict["reasons"]
    assert reason["text"].startswith(
        "item 2 of 3: required decision 'Payable amount' skipped: "
    )
    payable = [o.get("Payable amount") for o in state["context"]["decisions"]["lines"]]
    assert payable == ["351", None, "675"]
    events = _line_events(state)
    assert [e["output"]["outcome"] for e in events] == ["ok", "refer", "ok", "refer"]
    assert events[1]["summary"].startswith("Item 2: Referred: required decision")


def test_an_item_whose_invoke_fails_fails_the_map_and_the_case_refers(world):
    verdict, machine, checks, state = _lines_run(world, fail_on=Decimal("200"))
    assert "lines.error" in machine.visited and "lines.join" not in machine.visited
    assert verdict["verdict"] == "refer"
    errors = [e for e in state["events"] if e["type"] == "error"]
    assert [(e["stepId"], e["output"]["code"]) for e in errors] == [
        ("lines", "RuntimeError")
    ]
    assert "lines" not in state["context"]["decisions"]
