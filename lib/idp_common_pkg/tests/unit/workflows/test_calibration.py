# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Calibration (SPEC section 9, D-23): calibration sets and their versions, workflow runs
executed through the ASL interpreter with the real step runner, the run's isolation from
the live policy and accumulator tables, scripted human tasks, agent outputs and awaited
documents, captured actions on a draft, rule-set runs, the comparison, approval that
needs no run, and the check of a rule set against a workflow template's ``requires``."""

from __future__ import annotations

import copy
import json
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.calibration import (
    MAX_CASES,
    CalibrationConflict,
    CalibrationError,
    CalibrationStore,
    SandboxPolicyStore,
    compare,
    set_pk,
    validate_case,
    version_sk,
)
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.documents import TaskTokens
from idp_common.workflows.policies import PolicyError, PolicyNotFound, PolicyStore
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.steps import StepRunner, _comparable

from .asl_sim import Machine
from .test_actions_and_agents import (
    LETTER_SCHEMA,
    StubBedrock,
    StubCallbacks,
    _cases_table,
    _plain_table,
    rfi_definition,
)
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
    parameters_rule_set,
    policy,
    record_rule_set_definition,
    recorded_metrics,
    rule_set,
)

pytestmark = pytest.mark.unit

ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}), email="a@example.com")
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))
DESIGNER = wf.Principal("service", "aws:1:designer", roles=frozenset({"designer"}))
MODEL = "us.anthropic.claude-sonnet-5"
DRAFT_MACHINE = ARN_PREFIX + "idp-wf-claim-d1"
#: What a case reports for the engine's recorded refusal (``refused-java-function``).
REFUSED = "the decision engine refused the model: MODEL_REFUSED"


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb")
        cases = CaseStore(_cases_table(resource))
        definitions = DefinitionStore(_plain_table(resource, "workflows"))
        policies_table = _plain_table(resource, "policies")
        sfn = StubStepFunctions()
        callbacks = StubCallbacks()
        golden = GoldenEngine()
        api = wf.Api(
            cases=cases,
            definitions=definitions,
            policies=PolicyStore(policies_table),
            state_machines=StateMachines(
                client=sfn,
                stack_name="idp",
                arn_prefix=ARN_PREFIX,
                role_arn="arn:aws-test:iam::111122223333:role/wf",
                step_function_arn=STEP_FUNCTION_ARN,
            ),
            agent_model_id=MODEL,
            engine=GoldenEngine().engine(),
        )
        bedrock = StubBedrock([])
        from idp_common.workflows.agent_steps import AgentCaller

        runner = StepRunner(
            cases,
            definitions,
            policies=PolicyStore(policies_table),
            engine=golden.engine(),
            agents=AgentCaller(bedrock, MODEL),
            callbacks=TaskTokens(callbacks),
        )
        yield {
            "api": api,
            "sfn": sfn,
            "runner": runner,
            "callbacks": callbacks,
            "bedrock": bedrock,
            "policies": policies_table,
            "golden": golden,
        }


def _claim_setup(world, who=AUTHOR) -> None:
    api = world["api"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    draft = api.call(who, "putWorkflowDraft", {"definition": claim_definition()})
    assert draft["problems"] == []


def _claim_case(name="covered", **expected) -> dict[str, Any]:
    return {
        "name": name,
        "inputs": dict(CLAIM_INPUTS),
        "policy": policy(),
        "accumulatorsBefore": {"deductible": "0", "limit": "1000.00"},
        "expected": expected or {"verdict": "approve", "amount": "486.00"},
    }


def _run_executions(world, *, check_replay: bool = True) -> list[Any]:
    """Run every execution the stub started, through the ASL interpreter and the real
    step runner, checking replay against the execution's context at every step."""
    sfn, runner, callbacks = world["sfn"], world["runner"], world["callbacks"]
    outputs = []
    pending = list(sfn.executions)
    sfn.executions.clear()
    for execution in pending:
        asl = json.loads(sfn.machines[execution["stateMachineArn"]]["definition"])

        def run_and_check(arguments):
            case_id = arguments["caseId"]
            before = len(runner.cases.events(case_id))
            result = runner.run(arguments)
            if check_replay:
                events = runner.cases.events(case_id)
                own = next(
                    (e for e in events[before:] if e["type"] != "context_exported"),
                    None,
                )
                at = own["seq"] - 1 if own else events[-1]["seq"]
                replayed = fold(events, at_seq=at)
                context = arguments["context"]
                keys = arguments.get("exportKeys")  # inside a fork branch
                names = (
                    [k for k in keys if k in context]
                    if keys is not None
                    else sorted(set(context) | set(replayed))
                )
                for name in names:
                    assert _comparable(replayed.get(name)) == _comparable(
                        context.get(name)
                    ), f"{arguments['kind']} {arguments['stepId']}: replay of {name}"
            return result

        def invoke(resource, arguments):
            if not resource.endswith(":lambda:invoke.waitForTaskToken"):
                assert resource == STEP_FUNCTION_ARN
                return run_and_check(arguments)
            sent = len(callbacks.sent)
            run_and_check(arguments["Payload"])
            # A calibration step resolves its own token before it returns.
            assert len(callbacks.sent) == sent + 1, "the step left its token waiting"
            return callbacks.sent[-1]["output"]

        outputs.append(Machine(asl, invoke).run(json.loads(execution["input"])))
    return outputs


def _scan(table) -> list[dict[str, Any]]:
    return table.scan()["Items"]


# --- calibration sets ----------------------------------------------------------------


def test_every_change_to_a_set_bumps_its_version(world):
    api = world["api"]
    _claim_setup(world)
    put = api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )
    assert put["setVersion"] == 1 and put["updatedBy"] == AUTHOR.actor()
    # The same case again changes nothing, and is not a new version.
    again = api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )
    assert again["setVersion"] == 1
    edited = api.call(
        AUTHOR,
        "updateCalibrationCase",
        {
            "workflowId": "claim",
            "name": "covered",
            "expected": {"verdict": "approve", "amount": "480.00"},
        },
    )
    assert edited["setVersion"] == 2
    assert edited["expected"] == {"verdict": "approve", "amount": "480.00"}
    assert edited["editedBy"] == AUTHOR.actor() and edited["editedAt"]
    # Only expected changed: the rest of the case is as it was put.
    assert edited["inputs"] == CLAIM_INPUTS
    listed = api.call(AUTHOR, "listCalibrationCases", {"workflowId": "claim"})
    assert listed["setVersion"] == 2 and listed["items"][0]["editedAt"]
    deleted = api.call(
        AUTHOR, "deleteCalibrationCase", {"workflowId": "claim", "name": "covered"}
    )
    assert deleted == {"name": "covered", "deleted": True, "setVersion": 3}
    gone = api.call(
        AUTHOR, "deleteCalibrationCase", {"workflowId": "claim", "name": "covered"}
    )
    assert gone["deleted"] is False and gone["setVersion"] == 3


def test_a_set_belongs_to_an_existing_workflow_or_rule_set(world):
    with pytest.raises(wf.NotFound):
        world["api"].call(AUTHOR, "listCalibrationCases", {"workflowId": "nope"})
    with pytest.raises(wf.NotFound):
        world["api"].call(AUTHOR, "listCalibrationCases", {"ruleSetId": "nope"})


def test_updating_a_missing_case_is_not_found(world):
    _claim_setup(world)
    with pytest.raises(wf.NotFound):
        world["api"].call(
            AUTHOR,
            "updateCalibrationCase",
            {"workflowId": "claim", "name": "x", "expected": {"verdict": "approve"}},
        )


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({"expected": {"verdict": "approve", "amount": 486.1}}, "decimal text"),
        ({"expected": {"amount": "1"}}, "expected.verdict"),
        ({"expected": {"verdict": "approve", "colour": "x"}}, "unknown fields"),
        ({"documents": [{"class": "Invoice", "key": "a.pdf"}]}, "keyed by step id"),
        ({"documents": {"read": "https://x"}}, "s3:// URI"),
        *(
            ({"documents": {"read": {"facts": {}, "sections": sections}}}, "sections")
            for sections in (
                5,
                ["Invoice"],
                [{"class": 7, "pages": [1], "facts": {}}],
                [{"class": "Invoice", "facts": {}}],
                [{"class": "Invoice", "pages": [1]}],
            )
        ),
        ({"answers": {"review": "yes"}}, "must be an object"),
        ({"records": [{"name": "Northside"}]}, "records must be an object keyed by"),
        ({"records": {"clinic": "c-17"}}, "records.clinic must be an object"),
        ({"policy": "probe"}, "policy record"),
        ({"policy": {"policyNumber": "P"}}, "policy: "),
        ({"name": "a#b"}, "case.name"),
        ({"accumulatorsBefore": {"deductible": 1.5}}, "decimal text"),
    ],
)
def test_a_malformed_case_is_refused(change, needle):
    case = {**_claim_case(), **change}
    with pytest.raises(CalibrationError, match=needle):
        validate_case("workflow", case)


def test_a_set_holds_a_bounded_number_of_cases(world):
    api = world["api"]
    _claim_setup(world)
    store = CalibrationStore(api.definitions.table)
    for index in range(MAX_CASES):
        store.put_case(
            "workflow", "claim", _claim_case(f"case {index}"), by=AUTHOR.actor()
        )
    with pytest.raises(wf.BadRequest, match="at most"):
        api.call(
            AUTHOR,
            "putCalibrationCase",
            {"workflowId": "claim", "case": _claim_case("one more")},
        )


# --- a set's versions ------------------------------------------------------------------


def _versions(api, **args):
    return api.call(AUTHOR, "listCalibrationSetVersions", args)["items"]


def _diff(api, old, new, **target):
    return api.call(AUTHOR, "diffCalibrationSet", {**target, "from": old, "to": new})


def test_each_change_to_a_set_keeps_its_version(world):
    api = world["api"]
    _claim_setup(world)
    target = {"workflowId": "claim"}
    assert _versions(api, **target) == []
    api.call(AUTHOR, "putCalibrationCase", {**target, "case": _claim_case("a")})
    api.call(DESIGNER, "putCalibrationCase", {**target, "case": _claim_case("b")})
    # A put that changes nothing keeps no version.
    api.call(AUTHOR, "putCalibrationCase", {**target, "case": _claim_case("b")})
    api.call(
        AUTHOR,
        "updateCalibrationCase",
        {**target, "name": "a", "expected": {"verdict": "decline"}},
    )
    api.call(AUTHOR, "deleteCalibrationCase", {**target, "name": "b"})
    versions = _versions(api, **target)
    assert [v["setVersion"] for v in versions] == [4, 3, 2, 1]
    assert [v["by"] for v in versions] == [
        AUTHOR.actor(),
        AUTHOR.actor(),
        DESIGNER.actor(),
        AUTHOR.actor(),
    ]
    assert all(v["at"] for v in versions)
    four, three, two, one = (v["cases"] for v in versions)
    assert [[c["name"] for c in cases] for cases in (four, three, two, one)] == [
        ["a"],
        ["a", "b"],
        ["a", "b"],
        ["a"],
    ]
    # Per case: its name, a hash of its content and its expected outcome.
    assert set(one[0]) == {"name", "hash", "expected"}
    assert one[0]["expected"] == {"verdict": "approve", "amount": "486.00"}
    assert three[0]["expected"] == four[0]["expected"] == {"verdict": "decline"}
    assert one[0]["hash"] == two[0]["hash"] != three[0]["hash"] == four[0]["hash"]
    assert two[1] == three[1]
    # A run records the version it read, so its results are for that version's cases.
    run = api.call(AUTHOR, "startCalibrationRun", {**target, "revision": 1})
    assert run["setVersion"] == 4
    assert [c["name"] for c in run["cases"]] == [c["name"] for c in four]


def test_a_listing_holds_the_newest_versions_up_to_its_limit(world):
    api = world["api"]
    _claim_setup(world)
    store = CalibrationStore(api.definitions.table)
    store.put_case("workflow", "claim", _claim_case("a"), by=AUTHOR.actor())
    for amount in range(51):
        store.update_expected(
            "workflow",
            "claim",
            "a",
            {"verdict": "approve", "amount": str(amount)},
            by=AUTHOR.actor(),
        )
    target = {"workflowId": "claim"}
    listed = [v["setVersion"] for v in _versions(api, **target)]
    assert listed == list(range(52, 32, -1))
    assert [v["setVersion"] for v in _versions(api, **target, limit=2)] == [52, 51]
    assert len(_versions(api, **target, limit=99)) == 50


def test_the_diff_of_two_versions_names_what_changed(world):
    api = world["api"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    target = {"ruleSetId": "hpm"}

    def put(name, billed=None, **expected):
        case = {
            "name": name,
            "facts": {} if billed is None else {"Billed amount": billed},
            "expected": expected or {"verdict": "approve"},
        }
        api.call(AUTHOR, "putCalibrationCase", {**target, "case": case})

    put("kept", "100")  # 1
    put("facts change", "200")  # 2
    put("expected change", "300")  # 3
    put("removed")  # 4
    put("facts change", "250")  # 5
    api.call(
        AUTHOR,
        "updateCalibrationCase",
        {**target, "name": "expected change", "expected": {"verdict": "decline"}},
    )  # 6
    api.call(AUTHOR, "deleteCalibrationCase", {**target, "name": "removed"})  # 7
    put("added")  # 8
    assert _diff(api, 4, 8, **target) == {
        "added": ["added"],
        "removed": ["removed"],
        "changed": [
            {
                "name": "expected change",
                "expected": {
                    "from": {"verdict": "approve"},
                    "to": {"verdict": "decline"},
                },
            },
            {"name": "facts change"},
        ],
    }
    assert _diff(api, 8, 4, **target)["added"] == ["removed"]
    assert _diff(api, 8, 8, **target) == {"added": [], "removed": [], "changed": []}
    # The hash is of the case's content: changed, then changed back with its keys in
    # another order, it is the case it was.
    put("kept", "101")  # 9
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {
            **target,
            "case": {
                "expected": {"verdict": "approve"},
                "facts": {"Billed amount": "100"},
                "name": "kept",
            },
        },
    )  # 10
    assert _diff(api, 8, 9, **target)["changed"] == [{"name": "kept"}]
    assert _diff(api, 8, 10, **target)["changed"] == []
    with pytest.raises(wf.BadRequest, match="from is required"):
        api.call(AUTHOR, "diffCalibrationSet", {**target, "to": 2})


def test_a_set_changed_before_versions_were_kept_says_which_it_has(world):
    api = world["api"]
    _claim_setup(world)
    table = api.definitions.table
    store = CalibrationStore(table)
    store.put_case("workflow", "claim", _claim_case("a"), by=AUTHOR.actor())
    store.put_case("workflow", "claim", _claim_case("b"), by=AUTHOR.actor())
    # A set at version 2 that keeps no version, as one changed before versions were.
    for version in (1, 2):
        table.delete_item(
            Key={"PK": set_pk("workflow", "claim"), "SK": version_sk(version)}
        )
    target = {"workflowId": "claim"}
    assert _versions(api, **target) == []
    with pytest.raises(wf.NotFound) as refused:
        _diff(api, 1, 2, **target)
    assert str(refused.value) == (
        "version 1 of the calibration set of claim is from before versions were "
        "kept; none is kept yet, and the next change to the set keeps one"
    )
    api.call(AUTHOR, "deleteCalibrationCase", {**target, "name": "a"})
    (kept,) = _versions(api, **target)
    assert (kept["setVersion"], [c["name"] for c in kept["cases"]]) == (3, ["b"])
    with pytest.raises(
        wf.NotFound, match="before versions were kept; the oldest kept is version 3"
    ):
        _diff(api, 2, 3, **target)
    with pytest.raises(wf.NotFound, match="has no version 4; it is at version 3"):
        _diff(api, 3, 4, **target)


def test_two_changes_to_one_set_at_once_cannot_both_land(world):
    """Here another change lands after this one read the set: it answers Conflict, so
    each kept version is the set as it was."""
    _claim_setup(world)
    table = world["api"].definitions.table
    store, other = CalibrationStore(table), CalibrationStore(table)
    store.put_case("workflow", "claim", _claim_case("a"), by=AUTHOR.actor())
    read = store._case_items

    def read_then_another_change(kind, item_id):
        items = read(kind, item_id)
        other.put_case(kind, item_id, _claim_case("b"), by=AUTHOR.actor())
        return items

    store._case_items = read_then_another_change
    with pytest.raises(CalibrationConflict, match="or its set changed concurrently"):
        store.put_case("workflow", "claim", _claim_case("c"), by=AUTHOR.actor())
    assert [
        (v["setVersion"], [c["name"] for c in v["cases"]])
        for v in other.list_versions("workflow", "claim")
    ] == [(2, ["a", "b"]), (1, ["a"])]


def test_a_version_too_large_to_keep_is_refused(world, monkeypatch):
    from idp_common.workflows import calibration

    api = world["api"]
    _claim_setup(world)
    monkeypatch.setattr(calibration, "MAX_VERSION_BYTES", 1000)
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case("a")}
    )
    with pytest.raises(wf.BadRequest, match="too large to keep as a version"):
        api.call(
            AUTHOR,
            "putCalibrationCase",
            {
                "workflowId": "claim",
                "case": _claim_case("b", verdict="approve", missing=["x" * 900]),
            },
        )
    listed = api.call(AUTHOR, "listCalibrationCases", {"workflowId": "claim"})
    assert ([c["name"] for c in listed["items"]], listed["setVersion"]) == (["a"], 1)


# --- the comparison ----------------------------------------------------------------


def test_amounts_compare_as_decimals():
    actual = {"verdict": "approve", "amount": "486", "missing": [], "ruleHits": []}
    assert compare({"verdict": "approve", "amount": "486.00"}, actual) == []
    assert compare({"verdict": "approve", "amount": "486.01"}, actual) == [
        "amount: expected 486.01, got 486"
    ]
    assert compare({"verdict": "approve", "amount": None}, actual) == [
        "amount: expected none, got 486"
    ]
    # An expected outcome that names no amount does not compare one.
    assert compare({"verdict": "approve"}, actual) == []


def test_the_comparison_names_each_difference():
    actual = {
        "verdict": "info_not_found",
        "amount": None,
        "missing": ["Billed amount"],
        "ruleHits": [{"decision": "Coverage", "rule": "coverage-dental-illness"}],
    }
    assert (
        compare(
            {
                "verdict": "info_not_found",
                "missing": ["Billed amount"],
                "ruleHits": [
                    {"decision": "Coverage", "rule": "coverage-dental-illness"}
                ],
                "rules": [
                    "coverage-dental-illness",
                    "Coverage/coverage-dental-illness",
                ],
            },
            actual,
        )
        == []
    )
    assert compare(
        {
            "verdict": "approve",
            "missing": ["Date of service"],
            "ruleHits": [{"decision": "Coverage", "rule": "other"}],
            "rules": ["coverage/wellness"],
        },
        actual,
    ) == [
        "verdict: expected approve, got info_not_found",
        "missing: expected [Date of service], got [Billed amount]",
        "rule hit: Coverage / other did not match",
        "rule hit: coverage/wellness did not match",
    ]


# --- a workflow run -------------------------------------------------------------------


def test_a_draft_runs_on_its_own_state_machine_and_each_case_is_compared(world):
    api, sfn = world["api"], world["sfn"]
    _claim_setup(world)
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {
            "workflowId": "claim",
            "case": _claim_case(
                verdict="approve",
                amount="486.00",
                ruleHits=[{"decision": "Coverage", "rule": "coverage-dental-illness"}],
            ),
        },
    )
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {"workflowId": "claim", "case": _claim_case("declined", verdict="decline")},
    )
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    assert run["status"] == "running" and run["kind"] == "workflow"
    assert run["setVersion"] == 2 and run["counts"]["running"] == 2
    # The draft is compiled to its own state machine, which the cases run on.
    assert DRAFT_MACHINE in sfn.machines
    assert {e["stateMachineArn"] for e in sfn.executions} == {DRAFT_MACHINE}
    tags = {t["key"]: t["value"] for t in sfn.machines[DRAFT_MACHINE]["tags"]}
    assert tags["idp:calibration"] == "draft"
    outputs = _run_executions(world)
    assert len(outputs) == 2
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "failed" and done["finishedAt"]
    by_name = {c["name"]: c for c in done["cases"]}
    covered, declined = by_name["covered"], by_name["declined"]
    assert covered["status"] == "passed" and covered["passed"] is True
    assert covered["actual"]["verdict"] == "approve"
    assert covered["actual"]["amount"] == "486"
    assert {"decision": "Coverage", "rule": "coverage-dental-illness"} in covered[
        "actual"
    ]["ruleHits"]
    assert declined["status"] == "failed"
    assert declined["mismatches"] == ["verdict: expected decline, got approve"]
    assert done["counts"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "error": 0,
        "running": 0,
    }
    # The cases are test cases a Viewer cannot see, and they name their run.
    case = api.cases.get_case(covered["caseId"])
    assert case["test"] is True
    assert case["calibration"] == {"runId": run["runId"], "name": "covered"}
    listed = api.call(AUTHOR, "listCalibrationRuns", {"workflowId": "claim"})
    assert [r["runId"] for r in listed["items"]] == [run["runId"]]
    assert api.call(
        AUTHOR, "listCalibrationRuns", {"workflowId": "claim", "revision": 2}
    ) == {"items": []}


def test_a_case_pins_the_items_a_verdict_step_names_as_missing(world):
    api = world["api"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    api.call(AUTHOR, "putWorkflowDraft", {"definition": hold_definition()})
    for name, missing in (
        ("named", ["referral letter", "itemised invoice"]),
        ("one short", ["itemised invoice"]),
    ):
        case = _claim_case(name, verdict="hold", missing=missing)
        case["inputs"]["needs"] = HOLD_NEEDS
        api.call(AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": case})
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    _run_executions(world)
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    by_name = {c["name"]: c for c in done["cases"]}
    named, short = by_name["named"], by_name["one short"]
    assert named["status"] == "passed", named["mismatches"]
    assert named["actual"]["missing"] == ["itemised invoice", "referral letter"]
    assert short["status"] == "failed"
    assert short["mismatches"] == [
        "missing: expected [itemised invoice], got [itemised invoice, referral letter]"
    ]


def test_a_run_never_touches_the_live_policies_table(world):
    """The isolation guarantee: policy lookups read the case's fixture, and running
    totals start from the case's accumulatorsBefore and are written under the case's own
    CALRUN# namespace in the case table, never as live ACC# or POLICY# items."""
    api = world["api"]
    live = PolicyStore(world["policies"])
    # A live policy with the same number and a live total, which the run must ignore.
    live.put_policy(policy(declarations={"deductible_annual": "999.00"}), by={})
    live.apply("HPM-1", "2026-03-04", "c-live", {"limit": "5"}, expected_versions={})
    before = sorted(_scan(world["policies"]), key=lambda i: (i["PK"], i["SK"]))
    _claim_setup(world)
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    _run_executions(world)
    assert (
        api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})["status"]
        == "passed"
    )
    after = sorted(_scan(world["policies"]), key=lambda i: (i["PK"], i["SK"]))
    assert after == before, "a calibration run wrote to the live policies table"
    items = _scan(api.cases.table)
    sandbox = [i for i in items if i["PK"].startswith("CALRUN#")]
    assert {i["SK"] for i in sandbox} == {"deductible", "limit"}
    (case_id,) = {
        i["caseId"] for i in items if i.get("SK") == "META" and i.get("calibration")
    }
    scope = f"CALRUN#{run['runId']}#CASE#{case_id}#ACC#HPM-1#pet-1#"
    assert all(i["PK"].startswith(scope) for i in sandbox)
    # accumulatorsBefore plus the case's deltas (100 deductible, 486 limit).
    values = {i["SK"]: i["value"] for i in sandbox}
    assert values == {"deductible": "100", "limit": "1486.00"}
    assert not [i for i in items if i["PK"].startswith(("ACC#", "POLICY#"))]
    # Every item of the case expires; none indexes an identifier.
    own = [i for i in items if i["PK"] == f"CASE#{case_id}"] + sandbox
    assert own and all(int(i["expiresAt"]) > 0 for i in own)
    assert not [i for i in items if i["PK"].startswith("IDENT#")]
    # The live totals were read by nobody: the decision read the fixture's.
    assert world["golden"].requests[-1]["context"]["Deductible remaining"] == Decimal(
        "250.00"
    )


def test_cases_of_one_run_that_share_a_policy_keep_their_own_totals(world):
    """Each case starts from its own accumulatorsBefore. Two cases on the same policy
    number in one run must neither see each other's deltas nor write the same items:
    sharing them made a later case's stale-read check refuse, and the case refer."""
    api = world["api"]
    _claim_setup(world)
    for name in ("first", "second"):
        api.call(
            AUTHOR,
            "putCalibrationCase",
            {"workflowId": "claim", "case": _claim_case(name)},
        )
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    _run_executions(world)
    result = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert [c["status"] for c in result["cases"]] == ["passed", "passed"]
    by_case: dict[str, dict[str, str]] = {}
    for item in _scan(api.cases.table):
        if item["PK"].startswith("CALRUN#") and "#ACC#" in item["PK"]:
            scope = item["PK"].split("#ACC#")[0]
            by_case.setdefault(scope, {})[item["SK"]] = item["value"]
    assert len(by_case) == 2
    assert all(v == {"deductible": "100", "limit": "1486.00"} for v in by_case.values())


def test_a_sandbox_needs_a_usable_case_id(world):
    for case_id in ("", "a#b"):
        with pytest.raises(PolicyError):
            SandboxPolicyStore(world["policies"], "cr-1", None, {}, 1, case_id)


def test_a_case_without_a_fixture_policy_finds_no_policy(world):
    store = SandboxPolicyStore(world["policies"], "cr-1", None, {}, 1, "c-1")
    with pytest.raises(PolicyNotFound):
        store.get_policy("HPM-1")
    fixture = SandboxPolicyStore(world["policies"], "cr-1", policy(), {}, 1, "c-1")
    with pytest.raises(PolicyNotFound):
        fixture.get_policy("HPM-2")
    assert fixture.get_policy("HPM-1")["policyNumber"] == "HPM-1"


def test_a_case_that_cannot_start_is_an_error_of_the_run(world):
    api = world["api"]
    _claim_setup(world)
    definition = claim_definition()
    definition["input"] = {"schema": {"type": "object", "required": ["policy_number"]}}
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {"workflowId": "claim", "case": {**_claim_case(), "inputs": {}}},
    )
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    assert run["status"] == "failed"
    (case,) = run["cases"]
    assert case["status"] == "error"
    assert "could not start" in case["mismatches"][0]
    assert world["sfn"].executions == []


def test_a_failed_execution_is_an_error_of_the_run(world):
    api = world["api"]
    _claim_setup(world)
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    (execution,) = world["sfn"].executions
    world["runner"].execution_ended(
        {"name": execution["name"], "status": "TIMED_OUT", "error": ""}
    )
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "failed"
    assert done["cases"][0]["status"] == "error"
    assert done["cases"][0]["mismatches"] == ["the execution timed out"]


def test_a_model_the_engine_refuses_is_an_error_of_a_workflow_run(world):
    """The case refers as at runtime, but its rules never ran: whatever it expected,
    it neither passes nor fails, and the run does not pass."""
    api = world["api"]
    _claim_setup(world)
    world["golden"].by_decisions[("Payable amount",)] = "refused-java-function"
    for case in (_claim_case("refers", verdict="refer"), _claim_case("approves")):
        api.call(AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": case})
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    _run_executions(world)
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "failed"
    assert done["counts"] == {
        "total": 2,
        "passed": 0,
        "failed": 0,
        "error": 2,
        "running": 0,
    }
    for case in done["cases"]:
        assert case["status"] == "error" and case["mismatches"][0] == REFUSED
        assert case["actual"]["verdict"] == "refer"
    (verdict,) = [
        e
        for e in api.cases.events(done["cases"][0]["caseId"])
        if e["type"] == "verdict"
    ]
    assert verdict["output"]["reasons"] == [{"text": REFUSED}]


def test_a_run_names_cases_of_the_set_or_stores_the_ones_it_is_given(world):
    api = world["api"]
    _claim_setup(world)
    for name in ("a", "b"):
        api.call(
            AUTHOR,
            "putCalibrationCase",
            {"workflowId": "claim", "case": _claim_case(name)},
        )
    run = api.call(
        AUTHOR,
        "startCalibrationRun",
        {"workflowId": "claim", "revision": 1, "cases": ["a"]},
    )
    assert run["partial"] is True and [c["name"] for c in run["cases"]] == ["a"]
    with pytest.raises(wf.BadRequest, match="no case named"):
        api.call(
            AUTHOR,
            "startCalibrationRun",
            {"workflowId": "claim", "revision": 1, "cases": ["zzz"]},
        )


def test_a_run_needs_cases(world):
    _claim_setup(world)
    with pytest.raises(wf.BadRequest, match="no cases"):
        world["api"].call(
            AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
        )


def test_the_draft_machine_name_has_the_step_functions_limit(world):
    api = world["api"]
    # <stack>-wf-<id>-d1 with a 20-character stack name and a 64-character id is 91.
    api.state_machines.stack_name = "s" * 20
    definition = claim_definition()
    definition["id"] = "c" * 64
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {"workflowId": definition["id"], "case": _claim_case()},
    )
    with pytest.raises(wf.Conflict, match="80"):
        api.call(
            AUTHOR,
            "startCalibrationRun",
            {"workflowId": definition["id"], "revision": 1},
        )
    assert api.call(
        AUTHOR, "listCalibrationRuns", {"workflowId": definition["id"]}
    ) == {"items": []}


def test_a_second_run_of_the_draft_reuses_and_updates_its_machine(world):
    api, sfn = world["api"], world["sfn"]
    _claim_setup(world)
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )
    api.call(AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1})
    edited = claim_definition()
    edited["steps"][-1]["label"] = "Declined"
    api.call(AUTHOR, "putWorkflowDraft", {"definition": edited})
    sfn.calls.clear()
    api.call(AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1})
    assert "create" not in sfn.calls and "update" in sfn.calls
    assert list(sfn.machines) == [DRAFT_MACHINE]


def test_a_draft_with_a_decision_over_a_list_runs_and_each_case_is_compared(world):
    """The run's cases reach the verdicts their lines lead to: a line missing its bill
    ends the case in info_not_found, naming the bill."""
    api = world["api"]
    world["runner"].engine = LineEngine().engine()
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    draft = api.call(AUTHOR, "putWorkflowDraft", {"definition": for_each_definition()})
    assert draft["problems"] == []
    for name, lines, expected in (
        ("lines", [{"billed": "640"}, {"billed": "200"}], {"amount": "351.00"}),
        (
            "a line with no bill",
            [{"billed": "640"}, {}],
            {"verdict": "info_not_found", "missing": ["Billed amount"]},
        ),
    ):
        case = _claim_case(name, **{"verdict": "approve", **expected})
        case["inputs"]["lines"] = lines
        api.call(AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": case})
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    assert len(_run_executions(world)) == 2
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    by_name = {c["name"]: c for c in done["cases"]}
    assert done["status"] == "passed", [c["mismatches"] for c in done["cases"]]
    assert by_name["lines"]["actual"]["amount"] == "351"
    assert set(by_name["a line with no bill"]["actual"]["missing"]) == {"Billed amount"}


# --- scripted steps -------------------------------------------------------------------


def _rfi_case(**overrides: Any) -> dict[str, Any]:
    case = {
        "name": "letter sent",
        "inputs": {"claim_number": "CLM-1", "clinic": "Elm", "missing": ["notes"]},
        "answers": {
            "review": {"answers": {"send": True}, "drafts": {"letter": "Edited."}}
        },
        "agentOutputs": {"draft": {"text": "Dear Elm, please send the notes."}},
        "expected": {"verdict": "info_requested"},
    }
    case.update(overrides)
    return case


def _rfi_setup(world, case: dict[str, Any]) -> dict[str, Any]:
    api = world["api"]
    api.call(AUTHOR, "putWorkflowDraft", {"definition": rfi_definition()})
    api.call(AUTHOR, "putCalibrationCase", {"workflowId": "rfi", "case": case})
    return api.call(AUTHOR, "startCalibrationRun", {"workflowId": "rfi", "revision": 1})


def test_human_tasks_agents_and_actions_answer_from_the_script(world):
    run = _rfi_setup(world, _rfi_case())
    _run_executions(world)
    done = world["api"].call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "passed", done["cases"][0]["mismatches"]
    case_id = done["cases"][0]["caseId"]
    events = world["api"].cases.events(case_id)
    types = [e["type"] for e in events]
    # No task was created, nobody was asked, no model was called, nothing was sent.
    assert "task_created" not in types
    assert world["bedrock"].calls == []
    (answered,) = [e for e in events if e["type"] == "task_answered"]
    assert answered["actor"] == {"kind": "calibration", "id": run["runId"]}
    assert answered["output"]["drafts"] == {"letter": "Edited."}
    (agent,) = [e for e in events if e["type"] == "agent_output"]
    assert agent["output"]["scripted"] is True and agent["output"]["model"] is None
    (sent,) = [e for e in events if e["type"] == "action_sent"]
    assert sent["output"]["captured"] is True and sent["output"]["messageId"] is None
    # The person's edit reached the payload, as it would in production.
    assert sent["output"]["payload"]["letter"] == "Edited."
    from idp_common.workflows.tasks import TaskStore

    assert TaskStore(world["api"].cases.table).case_tasks(case_id) == []


def test_an_unscripted_agent_step_calls_the_model_and_says_so(world):
    world["bedrock"].answers = [{"text": "Dear Elm."}]
    run = _rfi_setup(world, _rfi_case(agentOutputs={}))
    _run_executions(world)
    done = world["api"].call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "passed"
    events = world["api"].cases.events(done["cases"][0]["caseId"])
    (agent,) = [e for e in events if e["type"] == "agent_output"]
    assert agent["output"]["scripted"] is False and agent["output"]["model"] == MODEL
    assert len(world["bedrock"].calls) == 1


def test_a_missing_scripted_answer_fails_the_case_whatever_its_verdict(world):
    """The task refers, and the expected verdict here is refer: the run must still fail,
    because the case did not exercise what it describes."""
    run = _rfi_setup(world, _rfi_case(answers={}, expected={"verdict": "refer"}))
    _run_executions(world, check_replay=False)
    done = world["api"].call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    (case,) = done["cases"]
    assert case["actual"]["verdict"] == "refer"
    assert done["status"] == "failed" and case["status"] == "failed"
    assert case["mismatches"] == [
        "script: the calibration case has no scripted answer for human task review"
    ]


def test_a_scripted_answer_is_checked_against_the_questionnaire(world):
    run = _rfi_setup(world, _rfi_case(answers={"review": {"send": "maybe"}}))
    _run_executions(world, check_replay=False)
    done = world["api"].call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "failed"
    assert "does not fit its questionnaire" in done["cases"][0]["mismatches"][0]


def test_a_scripted_agent_output_is_checked_against_its_schema(world):
    run = _rfi_setup(world, _rfi_case(agentOutputs={"draft": {"subject": "no text"}}))
    _run_executions(world, check_replay=False)
    done = world["api"].call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "failed"
    assert "does not match its schema" in done["cases"][0]["mismatches"][0]
    assert LETTER_SCHEMA["required"] == ["text"]


def _record_definition() -> dict[str, Any]:
    """The claim workflow with a record lookup of the treating clinic before the fork;
    a clinic with no record declines the claim."""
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
    return definition


def test_a_record_lookup_answers_from_the_script_and_never_reads_s3(world):
    api, runner = world["api"], world["runner"]
    # A bucket the step could read, which a calibration case must not.
    runner.s3, runner.input_bucket = MagicMock(), "idp-input"
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    api.call(AUTHOR, "putWorkflowDraft", {"definition": _record_definition()})
    inputs = {**CLAIM_INPUTS, "clinic_id": "c-17"}
    scripted = {
        **_claim_case("scripted"),
        "inputs": inputs,
        "records": {"clinic": {"name": "Northside Clinic", "copay": 12.5}},
    }
    unscripted = {**_claim_case("unscripted", verdict="decline"), "inputs": inputs}
    for case in (scripted, unscripted):
        api.call(AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": case})
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    _run_executions(world)
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "passed", [c["mismatches"] for c in done["cases"]]
    assert runner.s3.method_calls == []
    by_name = {c["name"]: c for c in done["cases"]}
    key = "workflow-records/clinics/c-17.json"

    def lookup(name):
        (read,) = [
            e["output"]
            for e in api.cases.events(by_name[name]["caseId"])
            if e["type"] == "lookup_result" and e["stepId"] == "clinic"
        ]
        return read

    assert lookup("scripted") == {
        "service": "record",
        "found": True,
        "key": key,
        "scripted": True,
    }
    # The record reaches the case as a file's would, a fraction as decimal text.
    state = api.call(AUTHOR, "getCaseState", {"caseId": by_name["scripted"]["caseId"]})
    assert state["context"]["clinic"] == {"name": "Northside Clinic", "copay": "12.5"}
    # A step the script gives no record finds none, and goes to its onNotFound.
    assert lookup("unscripted") == {"service": "record", "found": False, "key": key}
    assert by_name["unscripted"]["actual"]["verdict"] == "decline"


def test_a_scripted_record_binds_the_rule_set_it_names_a_draft_too(world):
    """A scripted record that names the rule set binds the case as a record read from the
    InputBucket does, and, as for a fixture policy, the rule set may be a draft."""
    api = world["api"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})  # revision 1, a draft
    api.call(AUTHOR, "putWorkflowDraft", {"definition": record_rule_set_definition()})
    case = {
        "name": "clinic",
        "inputs": {**CLAIM_INPUTS, "clinic_id": "c-17"},
        "records": {
            "clinic": {
                "name": "Northside Clinic",
                "ruleSet": {"id": "hpm", "revision": 1},
            }
        },
        "expected": {"verdict": "approve"},
    }
    api.call(AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": case})
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    _run_executions(world)
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "passed", [c["mismatches"] for c in done["cases"]]
    (result,) = done["cases"]
    (read,) = [
        e["output"]
        for e in api.cases.events(result["caseId"])
        if e["type"] == "lookup_result"
    ]
    assert read["scripted"] is True
    assert read["ruleSet"] == {"id": "hpm", "revision": 1}
    assert api.cases.get_case(result["caseId"])["ruleSet"] == {
        "id": "hpm",
        "revision": 1,
    }


def _wait_definition() -> dict[str, Any]:
    return {
        "schema": "idp-workflow/1",
        "id": "vet",
        "name": "Vet notes",
        "identifiers": ["claim_number"],
        "steps": [
            {
                "id": "notes",
                "type": "wait_document",
                "title": "Vet notes",
                "correlateBy": "claim_number",
                "documentClass": "VetNotes",
                "export": {"as": "{% $merge([$context, {'vet': $output.facts}]) %}"},
            },
            {
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "seen",
                        "when": "{% $context.vet.condition = 'dental' %}",
                        "then": "approve",
                    }
                ],
                "default": "decline",
            },
            {"id": "approve", "type": "verdict", "verdict": "approve"},
            {"id": "decline", "type": "verdict", "verdict": "decline"},
        ],
    }


@pytest.mark.parametrize(
    ("document", "verdict", "status"),
    [
        ({"class": "VetNotes", "facts": {"condition": "dental"}}, "approve", "passed"),
        ({"class": "Invoice", "facts": {"condition": "dental"}}, "refer", "failed"),
        (None, "refer", "failed"),
    ],
)
def test_an_awaited_document_is_the_scripted_one(world, document, verdict, status):
    api = world["api"]
    api.call(AUTHOR, "putWorkflowDraft", {"definition": _wait_definition()})
    case = {
        "name": "notes arrive",
        "inputs": {"claim_number": "CLM-9"},
        "documents": {"notes": document} if document else {},
        "expected": {"verdict": "approve"},
    }
    api.call(AUTHOR, "putCalibrationCase", {"workflowId": "vet", "case": case})
    run = api.call(AUTHOR, "startCalibrationRun", {"workflowId": "vet", "revision": 1})
    _run_executions(world, check_replay=document is not None and status == "passed")
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["cases"][0]["actual"]["verdict"] == verdict
    assert done["cases"][0]["status"] == status
    events = api.cases.events(done["cases"][0]["caseId"])
    # Nothing waits for a correlated document: no waiter is registered.
    assert "wait_started" not in [e["type"] for e in events]
    assert not [i for i in _scan(api.cases.table) if i["PK"].startswith("WAIT")]
    if status == "passed":
        (resolved,) = [e for e in events if e["type"] == "wait_resolved"]
        assert resolved["output"]["method"] == "calibration"


def _read_definition() -> dict[str, Any]:
    return {
        "schema": "idp-workflow/1",
        "id": "read",
        "name": "Read an invoice",
        "steps": [
            {
                "id": "invoice",
                "type": "run_profile",
                "title": "Invoice",
                "profile": "claims",
                "document": "{% $input.invoice %}",
                "export": {"as": "{% $merge([$context, {'bill': $output.facts}]) %}"},
            },
            {
                "id": "done",
                "type": "verdict",
                "verdict": "approve",
                "amount": "{% $context.bill.total %}",
            },
        ],
    }


class FakeSubmitter:
    """Records what a run_profile step submits, and plays the host by resolving the
    token with a processed result."""

    def __init__(self, tokens: TaskTokens) -> None:
        self.tokens = tokens
        self.calls: list[dict[str, Any]] = []

    def submit(self, case, step_id, step, args, output_schema=None, calibration=""):
        self.calls.append({"document": args["document"], "calibration": calibration})
        self.tokens.succeed(
            args["taskToken"],
            {
                "status": "ok",
                "output": {
                    "status": "COMPLETED",
                    "class": "Invoice",
                    "facts": {"total": "12.00"},
                    "documentKey": "k",
                },
            },
        )
        return {"status": "submitted", "output": {}}


def test_a_run_profile_step_answers_from_scripted_facts_or_processes_the_case_document(
    world,
):
    api, runner = world["api"], world["runner"]
    runner.documents = FakeSubmitter(TaskTokens(world["callbacks"]))
    api.call(AUTHOR, "putWorkflowDraft", {"definition": _read_definition()})
    inputs = {"invoice": "s3://input/production.pdf"}
    scripted = {
        "name": "scripted",
        "inputs": inputs,
        "documents": {"invoice": {"class": "Invoice", "facts": {"total": "486.00"}}},
        "expected": {"verdict": "approve", "amount": "486"},
    }
    processed = {
        "name": "processed",
        "inputs": inputs,
        "documents": {"invoice": "s3://test-sets/claims/invoice.pdf"},
        "expected": {"verdict": "approve", "amount": "12"},
    }
    for case in (scripted, processed):
        api.call(AUTHOR, "putCalibrationCase", {"workflowId": "read", "case": case})
    run = api.call(AUTHOR, "startCalibrationRun", {"workflowId": "read", "revision": 1})
    _run_executions(world, check_replay=False)
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "passed", [c["mismatches"] for c in done["cases"]]
    # Only the processed case reached the host, with its own document, as calibration.
    assert runner.documents.calls == [
        {"document": "s3://test-sets/claims/invoice.pdf", "calibration": run["runId"]}
    ]
    scripted_id = next(c["caseId"] for c in done["cases"] if c["name"] == "scripted")
    context = fold(api.cases.events(scripted_id))
    assert context["facts"]["invoice"] == {"total": "486.00"}
    assert context["documents"][0]["key"] == "calibration/invoice"


def test_a_scripted_document_answers_with_the_sections_it_gives(world):
    """A scripted result's sections reach the step's output as a processed document's
    do, and a script that gives none answers with none."""
    api, callbacks = world["api"], world["callbacks"]
    definition = _read_definition()
    definition["steps"][0]["export"]["as"] = (
        "{% $merge([$context, {'bill': $output.facts, 'parts': $output.sections}]) %}"
    )
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    sections = [
        {"class": "Invoice", "pages": [1], "facts": {"total": "486.00"}},
        {"class": "Invoice", "pages": [2], "facts": {"total": 12.5}},
    ]
    for name, given in (("sections", {"sections": sections}), ("facts only", {})):
        document = {"class": "Invoice", "facts": {"total": "486.00"}, **given}
        case = {
            "name": name,
            "inputs": {"invoice": "s3://input/a.pdf"},
            "documents": {"invoice": document},
            "expected": {"verdict": "approve", "amount": "486"},
        }
        api.call(AUTHOR, "putCalibrationCase", {"workflowId": "read", "case": case})
    run = api.call(AUTHOR, "startCalibrationRun", {"workflowId": "read", "revision": 1})
    _run_executions(world)
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert done["status"] == "passed", [c["mismatches"] for c in done["cases"]]
    # As a processed document's: a number with a fraction is decimal text.
    expected = [
        {"class": "Invoice", "pages": [1], "facts": {"total": "486.00"}},
        {"class": "Invoice", "pages": [2], "facts": {"total": "12.5"}},
    ]
    answered = sorted(
        (sent["output"]["output"]["sections"] for sent in callbacks.sent), key=len
    )
    assert answered == [[], expected]
    case_id = next(c["caseId"] for c in done["cases"] if c["name"] == "sections")
    state = api.call(AUTHOR, "getCaseState", {"caseId": case_id})
    assert state["context"]["parts"] == expected
    (result,) = [
        e["output"] for e in api.cases.events(case_id) if e["type"] == "document_result"
    ]
    assert [(s["class"], s["pages"]) for s in result["sections"]] == [
        ("Invoice", [1]),
        ("Invoice", [2]),
    ]


# --- rule-set runs --------------------------------------------------------------------


class OutcomeEngine:
    """An engine invoker for a rule set whose model decides ``Outcome`` and ``Payable
    amount`` from ``Billed amount``; a missing amount leaves both null, with the trace
    that names the missing input."""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    def __call__(self, request: dict) -> dict:
        if request.get("action") == "validate":
            return {"ok": True, "models": []}
        self.requests.append(copy.deepcopy(request))
        billed = request["context"].get("Billed amount")
        if billed is None:
            return {
                "ok": True,
                "decisions": [
                    {"name": "Outcome", "status": "SKIPPED", "result": None},
                    {"name": "Payable amount", "status": "SKIPPED", "result": None},
                ],
                "trace": [
                    {
                        "kind": "decision",
                        "name": "Outcome",
                        "inputs": {"Billed amount": None},
                        "result": None,
                    }
                ],
            }
        return {
            "ok": True,
            "decisions": [
                {"name": "Outcome", "status": "SUCCEEDED", "result": "approve"},
                {
                    "name": "Payable amount",
                    "status": "SUCCEEDED",
                    "result": billed - Decimal("100"),
                },
            ],
            "trace": [
                {
                    "kind": "decision_table",
                    "node": "Outcome",
                    "matchedRules": ["outcome-covered"],
                }
            ],
        }


def test_a_rule_set_run_evaluates_each_case_in_the_request(world):
    from idp_common.decision_tables.kie import KieEngine

    api = world["api"]
    engine = OutcomeEngine()
    api.engine = KieEngine(invoke=engine)
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    cases = [
        {
            "name": "covered",
            "facts": {"Billed amount": "586.00"},
            "expected": {
                "verdict": "approve",
                "amount": "486.00",
                "rules": ["Outcome/outcome-covered"],
            },
        },
        {
            "name": "no amount",
            "facts": {},
            "expected": {"verdict": "info_not_found", "missing": ["Billed amount"]},
        },
        {
            "name": "wrong",
            "facts": {"Billed amount": "100"},
            "expected": {"verdict": "approve", "amount": "1.00"},
        },
    ]
    # The consumer's shape: the cases inline, and a workflow named beside the rule set.
    run = api.call(
        DESIGNER,
        "startCalibrationRun",
        {
            "ruleSetId": "hpm",
            "revision": 1,
            "cases": cases,
            "workflowId": "claim",
            "workflowRevision": 1,
        },
    )
    assert run["kind"] == "ruleSet" and run["ruleSet"] == "hpm@1"
    assert run["status"] == "failed" and run["finishedAt"]
    by_name = {c["name"]: c for c in run["cases"]}
    assert by_name["covered"]["status"] == "passed"
    assert by_name["covered"]["actual"]["amount"] == "486.00"
    assert by_name["no amount"]["status"] == "passed"
    assert by_name["wrong"]["mismatches"] == ["amount: expected 1.00, got 0"]
    # Decimal text reached the engine as a decimal; no state machine was involved.
    assert engine.requests[0]["context"]["Billed amount"] == Decimal("586.00")
    assert world["sfn"].machines == {} and world["sfn"].executions == []
    # The cases were stored in the rule set's set.
    listed = api.call(AUTHOR, "listCalibrationCases", {"ruleSetId": "hpm"})
    assert [c["name"] for c in listed["items"]] == ["covered", "no amount", "wrong"]


def test_a_rule_set_case_reads_the_decisions_its_outputs_name(world):
    """``outputs`` names the decisions a case reads its verdict and amount from;
    without it they are ``Outcome`` and ``Payable amount``."""
    from idp_common.decision_tables.kie import KieEngine

    api = world["api"]
    api.engine = KieEngine(invoke=OutcomeEngine())
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    cases = [
        {
            "name": "default outputs",
            "facts": {"Billed amount": "586.00"},
            "expected": {"verdict": "approve", "amount": "486.00"},
        },
        {
            # The amount read from the Outcome decision instead.
            "name": "named outputs",
            "facts": {"Billed amount": "586.00"},
            "outputs": {"amount": "Outcome"},
            "expected": {"verdict": "approve"},
        },
    ]

    run = api.call(
        DESIGNER,
        "startCalibrationRun",
        {"ruleSetId": "hpm", "revision": 1, "cases": cases},
    )

    by_name = {c["name"]: c for c in run["cases"]}
    assert by_name["default outputs"]["actual"]["amount"] == "486.00"
    assert by_name["named outputs"]["actual"]["amount"] == "approve"
    assert run["status"] == "passed"


def test_resent_cases_keep_an_expected_a_person_edited(world):
    from idp_common.decision_tables.kie import KieEngine

    api = world["api"]
    api.engine = KieEngine(invoke=OutcomeEngine())
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    case = {
        "name": "covered",
        "facts": {"Billed amount": "586.00"},
        "expected": {"verdict": "approve", "amount": "1.00"},
    }
    api.call(
        DESIGNER,
        "startCalibrationRun",
        {"ruleSetId": "hpm", "revision": 1, "cases": [case]},
    )
    api.call(
        AUTHOR,
        "updateCalibrationCase",
        {
            "ruleSetId": "hpm",
            "name": "covered",
            "expected": {"verdict": "approve", "amount": "486.00"},
        },
    )
    run = api.call(
        DESIGNER,
        "startCalibrationRun",
        {"ruleSetId": "hpm", "revision": 1, "cases": [case]},
    )
    assert run["status"] == "passed"
    assert run["cases"][0]["expected"]["amount"] == "486.00"


def _parameters_run(world, cases):
    from idp_common.decision_tables.kie import KieEngine

    api = world["api"]
    engine = OutcomeEngine()
    api.engine = KieEngine(invoke=engine)
    document = parameters_rule_set()
    del document["terms"]["filing_window_days"]["value"]  # a lookup with no default
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": document})
    run = api.call(
        DESIGNER,
        "startCalibrationRun",
        {"ruleSetId": "hpm-params", "revision": 1, "cases": cases},
    )
    return run, engine


def _case_of(model_facts, **fields):
    return {
        "model": "claim-assessment",
        "facts": {"Billed amount": "586.00", **model_facts},
        "expected": {"verdict": "approve", "amount": "486.00"},
        **fields,
    }


def test_a_rule_set_run_fills_the_parameters_the_facts_do_not_give(world):
    run, engine = _parameters_run(
        world,
        [
            {"name": "plain", **_case_of({})},
            {
                "name": "own values",
                **_case_of(
                    {"Parameters": {"reimbursement_rate": "80", "extra": "1"}},
                    policy={
                        "declarations": {"filing_days": 30, "deductible_annual": "250"}
                    },
                ),
            },
        ],
    )
    assert run["status"] == "passed"
    # Cases run in name order: "own values", then "plain".
    own, plain = engine.requests
    # Document and owner values and the lookup's default; the lookup with no default
    # is left out when the case has no policy, and computed parameters are the DMN's.
    assert plain["context"]["Parameters"] == {
        "deductible_annual": Decimal("100.00"),
        "annual_limit": Decimal("15000.00"),
        "reimbursement_rate": Decimal("90"),
        "large_claim_review_over": Decimal("5000.00"),
    }
    # A parameter the facts give wins, key by key. A lookup reads the case's policy
    # first, as at runtime: over the deductible's default, and for the lookup with none.
    assert own["context"]["Parameters"] == {
        "deductible_annual": Decimal("250"),
        "annual_limit": Decimal("15000.00"),
        "reimbursement_rate": Decimal("80"),
        "large_claim_review_over": Decimal("5000.00"),
        "filing_window_days": 30,
        "extra": Decimal("1"),
    }
    by_name = {c["name"]: c for c in run["cases"]}
    assert by_name["plain"]["actual"]["parametersFilled"] == {
        "deductible_annual": {
            "value": "100.00",
            "source": "lookup",
            "field": "declarations.deductible_annual",
            "usedDefault": True,
        },
        "annual_limit": {"value": "15000.00", "source": "document"},
        "reimbursement_rate": {"value": "90", "source": "document"},
        "large_claim_review_over": {"value": "5000.00", "source": "owner"},
    }
    filled = by_name["own values"]["actual"]["parametersFilled"]
    assert "reimbursement_rate" not in filled
    assert filled["deductible_annual"] == {
        "value": "250",
        "source": "lookup",
        "field": "declarations.deductible_annual",
    }
    assert filled["filing_window_days"] == {
        "value": 30,
        "source": "lookup",
        "field": "declarations.filing_days",
    }


def test_a_case_that_gives_every_parameter_records_nothing_filled(world):
    every = {
        "deductible_annual": "250.00",
        "annual_limit": "15000.00",
        "reimbursement_rate": "90",
        "large_claim_review_over": "5000.00",
    }
    run, engine = _parameters_run(
        world,
        [
            {"name": "all given", **_case_of({"Parameters": every})},
            {"name": "not an object", **_case_of({"Parameters": "none"})},
        ],
    )
    given, odd = engine.requests
    assert given["context"]["Parameters"]["deductible_annual"] == Decimal("250.00")
    assert odd["context"]["Parameters"] == "none"  # left as the case wrote it
    for case in run["cases"]:
        assert "parametersFilled" not in case["actual"]


def test_a_wrong_type_in_the_case_policy_is_an_error_that_names_no_value(world):
    run, engine = _parameters_run(
        world,
        [
            {
                "name": "bad policy",
                **_case_of({}, policy={"declarations": {"filing_days": "soon"}}),
            }
        ],
    )
    (case,) = run["cases"]
    assert case["status"] == "error" and engine.requests == []
    assert case["mismatches"][0] == (
        "parameter 'Days allowed to send a claim': the case's policy "
        "declarations.filing_days is not an integer value"
    )
    assert not any("soon" in m for m in case["mismatches"])


def test_a_model_the_engine_refuses_is_an_error_of_a_rule_set_run(world):
    """As in a workflow run: the case refers, but whatever it expected it neither
    passes nor fails, and the run does not pass."""
    api = world["api"]
    api.engine = GoldenEngine({(): "refused-java-function"}).engine()
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    run = api.call(
        AUTHOR,
        "startCalibrationRun",
        {
            "ruleSetId": "hpm",
            "revision": 1,
            "cases": [
                {"name": "refers", "facts": {}, "expected": {"verdict": "refer"}},
                {"name": "approves", "facts": {}, "expected": {"verdict": "approve"}},
            ],
        },
    )
    assert run["status"] == "failed"
    assert run["counts"] == {
        "total": 2,
        "passed": 0,
        "failed": 0,
        "error": 2,
        "running": 0,
    }
    for case in run["cases"]:
        assert case["status"] == "error" and case["mismatches"][0] == REFUSED
        assert case["actual"]["verdict"] == "refer"


def test_a_rule_set_case_policy_must_be_an_object():
    with pytest.raises(CalibrationError, match="policy must be an object"):
        validate_case(
            "ruleSet",
            {"name": "a", "facts": {}, "policy": "P-1", "expected": {"verdict": "x"}},
        )
    stored = validate_case(
        "ruleSet",
        {
            "name": "a",
            "facts": {},
            "policy": {"declarations": {"filing_days": 30}},
            "expected": {"verdict": "x"},
        },
    )
    assert stored["policy"] == {"declarations": {"filing_days": 30}}


def test_a_rule_set_run_needs_the_engine(world):
    api = world["api"]
    api.engine = None
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {
            "ruleSetId": "hpm",
            "case": {"name": "a", "facts": {}, "expected": {"verdict": "x"}},
        },
    )
    with pytest.raises(wf.UnknownOperation):
        api.call(AUTHOR, "startCalibrationRun", {"ruleSetId": "hpm", "revision": 1})


# --- D-23: activation needs a compile and reads no run ------------------------------


def _approve(world, **target):
    return world["api"].call(ADMIN, "approveRevision", {**target, "revision": 1})


def _compile_and_activate(world, **target):
    api = world["api"]
    compiled = api.call(AUTHOR, "compileRevision", {**target, "revision": 1})
    assert compiled["compiled"]["status"] == "ok", compiled["compiled"]["errors"]
    return api.call(ADMIN, "activateRevision", {**target, "revision": 1})


@pytest.mark.parametrize("who", [DESIGNER, AUTHOR], ids=["designer", "manual"])
def test_a_workflow_with_a_set_is_activated_without_a_run(world, who):
    api = world["api"]
    _claim_setup(world, who=who)
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )
    activated = _compile_and_activate(world, workflowId="claim")
    assert activated["status"] == "approved"
    assert activated["stateMachineArn"] == ARN_PREFIX + "idp-wf-claim-r1"
    assert activated["activated"]["checks"]["tests"] == {
        "status": "not run",
        "setVersion": 1,
    }


def test_a_revision_whose_run_failed_is_activated_and_records_the_run(world):
    api = world["api"]
    _claim_setup(world, who=DESIGNER)
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {"workflowId": "claim", "case": _claim_case("a", verdict="decline")},
    )
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case("b")}
    )
    run = api.call(
        AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1}
    )
    _run_executions(world)
    activated = _compile_and_activate(world, workflowId="claim")
    assert activated["status"] == "approved"
    (listed,) = api.call(AUTHOR, "listCalibrationRuns", {"workflowId": "claim"})[
        "items"
    ]
    assert activated["activated"]["checks"]["tests"] == {
        "status": "failed",
        "runId": run["runId"],
        "setVersion": 2,
        "startedAt": listed["startedAt"],
        "counts": {"total": 2, "passed": 1, "failed": 1, "error": 0},
    }


def test_the_tests_recorded_are_a_finished_full_run_of_the_text_on_the_set(world):
    """``checks.tests`` is the latest run of the revision that finished, ran the whole
    set at its current version, and started after the revision last changed."""
    api = world["api"]
    _claim_setup(world)
    for name in ("a", "b"):
        api.call(
            AUTHOR,
            "putCalibrationCase",
            {"workflowId": "claim", "case": _claim_case(name)},
        )

    def tests():
        rev = api.definitions.get_revision("workflow", "claim", 1)
        return api._tests_summary("workflow", "claim", 1, rev)

    def start(**args):
        return api.call(
            AUTHOR,
            "startCalibrationRun",
            {"workflowId": "claim", "revision": 1, **args},
        )["runId"]

    full = start()
    assert tests() == {"status": "not run", "setVersion": 2}  # still running
    _run_executions(world)
    assert tests()["runId"] == full and tests()["status"] == "passed"
    start(cases=["a"])
    _run_executions(world)
    assert tests()["runId"] == full  # a newer run of some cases does not replace it
    api.call(AUTHOR, "putWorkflowDraft", {"definition": claim_definition()})
    assert tests()["status"] == "not run"  # both started before the text last changed
    again = start()
    _run_executions(world)
    assert tests()["runId"] == again
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case("c")}
    )
    assert tests() == {"status": "not run", "setVersion": 3}  # the set changed since


def test_a_designer_rule_set_with_a_set_is_activated_without_a_run(world):
    api = world["api"]
    api.call(DESIGNER, "putRuleSetDraft", {"ruleSet": rule_set()})
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {
            "ruleSetId": "hpm",
            "case": {"name": "a", "facts": {}, "expected": {"verdict": "x"}},
        },
    )
    assert _compile_and_activate(world, ruleSetId="hpm")["status"] == "approved"


# --- a rule set against a workflow template's requires --------------------------------


def _with_requires(requires: dict[str, Any]) -> dict[str, Any]:
    definition = claim_definition()
    definition["requires"] = requires
    return definition


def _paired_workflow(world, requires: dict[str, Any]) -> None:
    """Rule set hpm live, and the claim workflow's draft with ``requires`` and one
    calibration case whose fixture policy names hpm: the pairing a compile checks."""
    api = world["api"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    _approve(world, ruleSetId="hpm")
    api.call(AUTHOR, "putWorkflowDraft", {"definition": _with_requires(requires)})
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )


@pytest.mark.parametrize(
    ("requires", "named"),
    [
        (
            {"terms": {"wellness_allowance": "money"}},
            "the template requires term 'wellness_allowance', which the rule set lacks",
        ),
        (
            {"terms": {"reimbursement_rate": "money"}},
            "the template requires term 'reimbursement_rate' as money; the rule set "
            "has percent",
        ),
        (
            {"decisions": ["Wellness allowance"]},
            "the template requires decision 'Wellness allowance', which no model in "
            "the rule set defines",
        ),
    ],
)
def test_a_workflow_does_not_compile_against_a_rule_set_its_cases_bind(
    world, requires, named
):
    _paired_workflow(world, requires)
    compiled = world["api"].call(
        AUTHOR, "compileRevision", {"workflowId": "claim", "revision": 1}
    )["compiled"]
    (error,) = compiled["errors"]
    assert (compiled["status"], error["code"]) == ("error", "requires.unmet")
    message = error["message"]
    assert message == (
        "rule set hpm revision 1 does not meet what workflow claim revision 1 "
        "requires: " + named
    )
    # Names and types only: no term's value.
    assert not any(value in message for value in ("100.00", "15000.00", "90"))


def test_a_workflow_whose_requires_the_rule_set_meets_is_approved(world):
    _paired_workflow(
        world,
        {
            "terms": {"deductible_annual": "money", "reimbursement_rate": "percent"},
            "decisions": ["Payable amount"],
        },
    )
    compiled = world["api"].call(
        AUTHOR, "compileRevision", {"workflowId": "claim", "revision": 1}
    )["compiled"]
    assert (compiled["status"], compiled["warnings"]) == ("ok", [])
    assert _approve(world, workflowId="claim")["status"] == "approved"


def test_a_rule_set_is_refused_against_a_live_workflow_whose_cases_bind_it(world):
    api = world["api"]
    _paired_workflow(world, {"terms": {"reimbursement_rate": "percent"}})
    _approve(world, workflowId="claim")
    lacking = rule_set()
    del lacking["terms"]["reimbursement_rate"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": lacking})
    approve = {"ruleSetId": "hpm", "revision": 2}
    with pytest.raises(wf.Conflict) as refused:
        api.call(ADMIN, "approveRevision", approve)
    assert (
        "rule set hpm revision 2 does not meet what workflow claim revision 1 "
        "requires: the template requires term 'reimbursement_rate', which the rule "
        "set lacks"
    ) in str(refused.value)
    mistyped = rule_set()
    mistyped["terms"]["reimbursement_rate"]["type"] = "number"
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": mistyped})
    with pytest.raises(wf.Conflict, match="'reimbursement_rate' as percent; the rule"):
        api.call(ADMIN, "approveRevision", approve)
    meeting = rule_set()
    meeting["terms"]["annual_limit"]["value"] = "20000.00"
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": meeting})
    assert api.call(ADMIN, "approveRevision", approve)["status"] == "approved"


def test_activating_a_rule_set_checks_the_live_workflows_it_would_serve(world):
    """The workflow went live after the rule set compiled, so only activation sees
    the pairing."""
    api = world["api"]
    _paired_workflow(world, {"terms": {"reimbursement_rate": "percent"}})
    lacking = rule_set()
    del lacking["terms"]["reimbursement_rate"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": lacking})
    target = {"ruleSetId": "hpm", "revision": 2}
    assert api.call(AUTHOR, "compileRevision", target)["compiled"]["status"] == "ok"
    _approve(world, workflowId="claim")
    with pytest.raises(wf.Conflict) as refused:
        api.call(ADMIN, "activateRevision", target)
    assert str(refused.value) == (
        "revision 2 of hpm cannot be activated: rule set hpm revision 2 does not meet "
        "what workflow claim revision 1 requires: the template requires term "
        "'reimbursement_rate', which the rule set lacks"
    )
    assert api.call(AUTHOR, "getWorkflowRevision", target)["status"] == "draft"


def test_a_rule_set_no_workflow_case_names_is_not_checked_against_requires(world):
    """The pairings are the ones calibration cases record; a rule set the live
    workflow's cases do not name is not paired with it."""
    api = world["api"]
    _paired_workflow(world, {"terms": {"reimbursement_rate": "percent"}})
    _approve(world, workflowId="claim")
    other = rule_set()
    other["id"] = "other"
    del other["terms"]["reimbursement_rate"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": other})
    assert _approve(world, ruleSetId="other")["status"] == "approved"


def test_a_service_cannot_approve(world):
    with pytest.raises(wf.Unauthorized):
        world["api"].call(
            DESIGNER, "approveRevision", {"workflowId": "claim", "revision": 1}
        )


# --- metrics ---------------------------------------------------------------------------


def test_a_calibration_run_emits_no_production_metric(world):
    """A run's cases are sandboxed from the metrics as from the live services: a
    passing case with a task, a model call, an action and an override that matches,
    a case that fails, and an execution that times out emit nothing."""
    metrics, lines = recorded_metrics()
    world["runner"].metrics = metrics
    world["api"].metrics = metrics
    api = world["api"]
    definition = rfi_definition()
    definition["taskTypes"]["approve_letter"]["override"] = {"when": "{% true %}"}
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    world["bedrock"].answers = [{"text": "Dear Elm."}]
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {"workflowId": "rfi", "case": _rfi_case(agentOutputs={})},
    )
    api.call(
        AUTHOR,
        "putCalibrationCase",
        {
            "workflowId": "rfi",
            "case": _rfi_case(name="unscripted", answers={}, expected={"verdict": "x"}),
        },
    )
    run = api.call(AUTHOR, "startCalibrationRun", {"workflowId": "rfi", "revision": 1})
    _run_executions(world, check_replay=False)
    done = api.call(AUTHOR, "getCalibrationRun", {"runId": run["runId"]})
    assert sorted(c["status"] for c in done["cases"]) == ["failed", "passed"]
    events = api.cases.events(
        next(c for c in done["cases"] if c["status"] == "passed")["caseId"]
    )
    # The model was called and its usage recorded, and still no cost was emitted.
    assert any(e["type"] == "agent_output" for e in events)
    _claim_setup(world)
    api.call(
        AUTHOR, "putCalibrationCase", {"workflowId": "claim", "case": _claim_case()}
    )
    api.call(AUTHOR, "startCalibrationRun", {"workflowId": "claim", "revision": 1})
    (execution,) = world["sfn"].executions
    world["runner"].execution_ended(
        {"name": execution["name"], "status": "TIMED_OUT", "error": ""}
    )
    assert lines == []
