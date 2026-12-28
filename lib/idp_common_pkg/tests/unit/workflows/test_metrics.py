# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Workflow metrics: the EMF emitter and its identifier guard, the default-refer rule
against the compiler, a task type's override condition compiled and run, the case cost,
and that a failing emitter never fails a step.

The per-site emissions are tested beside the code that emits them: tasks in
``test_tasks``, documents in ``test_documents``, correlation in ``test_correlation`` and
calibration suppression in ``test_calibration``. This module also runs whole cases
through ``asl_sim`` and checks every line they emitted for the case's identifiers.
"""

import copy
import json
import logging
from typing import Any

import boto3
import pytest
import yaml
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.compiler import (
    REFER,
    compile,
    refers_by_default,
    structural_problems,
)
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.metrics import (
    DIMENSIONS,
    METRICS,
    NAMESPACE,
    MetricRefused,
    WorkflowMetrics,
    case_cost_usd,
    error_code,
    is_straight_through,
    record,
    seconds_between,
)
from idp_common.workflows.models import (
    WorkflowDefinition,
    parse_definition,
    validate_definition,
)
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.steps import StepRunner
from idp_common.workflows.tasks import TaskStore

from .asl_sim import Machine
from .conftest import REPO
from .test_tasks import (
    ITEMS,
    QUESTIONS,
    StubCallbacks,
    _cases_table,
    _plain_table,
    task_definition,
)
from .workflow_fixtures import (
    ARN_PREFIX,
    CLAIM_INPUTS,
    STEP_FUNCTION_ARN,
    GoldenEngine,
    ReviewDesk,
    StubStepFunctions,
    claim_definition,
    emitted,
    make_table,
    policy,
    recorded_metrics,
    rule_set,
)

pytestmark = pytest.mark.unit

ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}), email="a@example.com")
AUTHOR = wf.Principal(
    "user", "sub-author", frozenset({"Author"}), email="w@example.com"
)
CLAIM_NUMBER = "CLM-2026-0001"
POLICY_NUMBER = "HPM-1"


def _valid_dimensions(name: str) -> dict[str, str]:
    values = {
        "WorkflowId": "claim",
        "Verdict": "approve",
        "TaskType": "approval",
        "StepKind": "human_task",
        "ErrorCode": "States.TaskFailed",
    }
    return {key: values[key] for key in METRICS[name][0]}


# --- the emitter and its guard ---------------------------------------------------------


@pytest.mark.parametrize("name", sorted(METRICS))
def test_a_line_carries_only_its_declared_dimensions_and_its_value(name):
    """The no-identifier guard: whatever a call site holds, a line has exactly the
    ``_aws`` block, StackName, the metric's declared dimensions and the value, and
    the ``_aws`` block names no other key."""
    dims = _valid_dimensions(name)
    line = record(name, 1, "idp-stack", dims, timestamp_ms=1)
    assert set(line) == {"_aws", "StackName", *dims, name}
    assert set(line["_aws"]) == {"Timestamp", "CloudWatchMetrics"}
    (directive,) = line["_aws"]["CloudWatchMetrics"]
    assert set(directive) == {"Namespace", "Dimensions", "Metrics"}
    assert directive["Namespace"] == NAMESPACE == "IDP/Workflows"
    (dimension_set,) = directive["Dimensions"]
    assert dimension_set[0] == "StackName"
    assert set(dimension_set) <= {"StackName", *DIMENSIONS}
    assert directive["Metrics"] == [{"Name": name, "Unit": METRICS[name][1]}]


@pytest.mark.parametrize(
    "extra",
    [
        {"CaseId": "c-0193f2a1b2c3d4e5f6a7b8c9"},
        {"ClaimNumber": CLAIM_NUMBER},
        {"PolicyNumber": POLICY_NUMBER},
        {"TaskId": "tk-abc"},
        {"DocumentKey": "workflows/c-1/read/claim.pdf"},
        {"total_amount": "486.10"},
    ],
)
def test_a_dimension_the_metric_does_not_declare_is_refused(extra, caplog):
    dims = {**_valid_dimensions("CasesStarted"), **extra}
    with pytest.raises(MetricRefused):
        record("CasesStarted", 1, "idp-stack", dims)
    metrics, lines = recorded_metrics()
    caplog.set_level(logging.DEBUG, logger="idp_common.workflows")
    metrics.emit("CasesStarted", 1, **dims)
    assert lines == []
    # Neither the refused key's value nor the name reaches the log.
    (value,) = extra.values()
    assert value not in caplog.text
    assert "CasesStarted was not emitted" in caplog.text


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("WorkflowId", CLAIM_NUMBER),
        ("WorkflowId", "s3://bucket/key.pdf"),
        ("Verdict", "Approved for $486.10"),
        ("TaskType", ""),
        ("ErrorCode", "Lambda.Unknown: CLM-2026-0001 not found"),
        ("StepKind", "HPM-1"),
    ],
)
def test_a_value_that_is_not_a_definition_level_name_is_refused(key, value, caplog):
    name = "StepErrors" if key in ("ErrorCode", "StepKind") else "CasesClosed"
    if key == "TaskType":
        name = "TasksCreated"
    dims = {**_valid_dimensions(name), key: value}
    metrics, lines = recorded_metrics()
    metrics.emit(name, 1, **dims)
    assert lines == []
    if value:
        assert value not in caplog.text


@pytest.mark.parametrize(
    ("name", "dims", "value"),
    [
        ("NotAMetric", {}, 1),
        ("CasesClosed", {"WorkflowId": "claim"}, 1),  # Verdict missing
        ("CaseCostUsd", {"WorkflowId": "claim"}, "0.12"),
        ("CaseCostUsd", {"WorkflowId": "claim"}, float("nan")),
        ("CasesStarted", {"WorkflowId": "claim"}, True),
    ],
)
def test_an_unknown_metric_a_missing_dimension_or_a_bad_value_is_refused(
    name, dims, value
):
    with pytest.raises(MetricRefused):
        record(name, value, "idp-stack", dims)


def test_a_stack_name_is_required_and_a_recorder_without_one_is_off():
    with pytest.raises(MetricRefused):
        record("CasesStarted", 1, "", {"WorkflowId": "claim"})
    assert WorkflowMetrics.for_stack("").enabled is False
    lines: list[str] = []
    WorkflowMetrics(write=lines.append).emit("CasesStarted", 1, WorkflowId="claim")
    assert lines == []


def test_an_emitter_that_fails_is_logged_and_swallowed(caplog):
    def broken(line: str) -> None:
        raise OSError("stdout is closed")

    metrics = WorkflowMetrics(stack_name="idp", enabled=True, write=broken)
    metrics.emit("CasesStarted", 1, WorkflowId="claim")  # does not raise
    assert "CasesStarted was not emitted" in caplog.text


def test_a_calibration_case_emits_nothing():
    metrics, lines = recorded_metrics()
    calibration = {"workflow": {"id": "claim"}, "calibration": {"runId": "r"}}
    metrics.case_metric(calibration, "CasesStarted", 1)
    assert metrics.for_case(calibration).enabled is False
    metrics.case_metric({"workflow": {"id": "claim"}}, "CasesStarted", 1)
    assert emitted(lines) == [("CasesStarted", {"WorkflowId": "claim"}, 1)]


def test_emitted_lines_go_to_stdout_as_one_json_line_each(capsys):
    WorkflowMetrics.for_stack("idp").emit("CasesStarted", 1, WorkflowId="claim")
    WorkflowMetrics.for_stack("idp").emit(
        "TaskWaitSeconds",
        2.5,
        **{
            "WorkflowId": "claim",
            "TaskType": "approval",
        },
    )
    first, second = capsys.readouterr().out.splitlines()
    assert json.loads(first)["CasesStarted"] == 1
    assert json.loads(second)["TaskWaitSeconds"] == 2.5


def test_helpers():
    assert seconds_between("2026-12-05T10:00:00.000Z", "2026-12-05T10:01:30.500Z") == (
        90.5
    )
    assert seconds_between("", "2026-12-05T10:00:00.000Z") is None
    assert seconds_between("2026-12-05T10:00:01Z", "2026-12-05T10:00:00Z") is None
    assert error_code("States.Timeout") == "States.Timeout"
    assert error_code("not a code: CLM-1") == "Unknown"
    assert error_code({"Error": "x"}) == "Unknown"
    assert is_straight_through([{"type": "case_started"}, {"type": "verdict"}])
    assert not is_straight_through([{"type": "task_created"}])


# --- cost ------------------------------------------------------------------------------


def _pricing_map() -> dict:
    """The shipped pricing, as the stack loads it into DefaultPricing."""
    from idp_common.config.models import PricingConfig
    from idp_common.reporting.pricing import build_pricing_map

    data = yaml.safe_load((REPO / "config_library/pricing.yaml").read_text())
    return build_pricing_map(PricingConfig.model_validate(data).pricing)


MODEL = "us.anthropic.claude-sonnet-5"


def _agent_event(model=MODEL, tokens_in=1000, tokens_out=200, kind="agent_output"):
    return {
        "type": kind,
        "output": {
            "metering": {
                f"Workflows/bedrock/{model}": {
                    "inputTokens": tokens_in,
                    "outputTokens": tokens_out,
                    "requests": 1,
                }
            }
        },
    }


def test_the_case_cost_prices_every_runtime_model_call_with_the_host_pricing():
    pricing = _pricing_map()
    rates = pricing[f"bedrock/{MODEL}"]
    events = [
        {"type": "case_started", "output": {}},
        _agent_event(),
        # An agent step whose answer never fit its schema still paid for its calls.
        _agent_event(tokens_in=500, tokens_out=100, kind="error"),
    ]
    expected = 1500 * rates["inputTokens"] + 300 * rates["outputTokens"]
    assert case_cost_usd(events, pricing) == pytest.approx(expected)


def test_a_case_without_model_calls_costs_nothing_and_a_pricing_gap_is_not_zero(caplog):
    assert case_cost_usd([{"type": "case_started"}], None) == 0.0
    assert case_cost_usd([_agent_event()], None) is None
    assert case_cost_usd([_agent_event(model="us.example.unpriced-1")], {}) is None
    pricing = _pricing_map()
    partly = case_cost_usd(
        [_agent_event(), _agent_event(model="us.example.unpriced-1")], pricing
    )
    assert partly == pytest.approx(case_cost_usd([_agent_event()], pricing))
    assert "have no price" in caplog.text


# --- refer by default ----------------------------------------------------------------


def _refer_definition() -> dict[str, Any]:
    decision = {
        "type": "decision",
        "model": "m",
        "inputs": "{% {'a': $input.a} %}",
    }
    return {
        "schema": "idp-workflow/1",
        "id": "refers",
        "models": {"m": "<definitions/>"},
        "steps": [
            {**decision, "id": "plain"},
            {**decision, "id": "routed", "onRefer": "manual"},
            {**decision, "id": "errors-only", "onError": "manual"},
            {
                "id": "both",
                "type": "fork",
                "branches": [
                    {"name": "a", "steps": [{**decision, "id": "inner-a"}]},
                    {"name": "b", "steps": [{**decision, "id": "inner-b"}]},
                ],
            },
            {
                "id": "caught",
                "type": "fork",
                # A fork names no onRefer: its onError takes its branches' refers.
                "onError": "manual",
                "branches": [
                    {"name": "a", "steps": [{**decision, "id": "inner-c"}]},
                    {"name": "b", "steps": [{**decision, "id": "inner-d"}]},
                ],
            },
            {
                "id": "read",
                "type": "run_profile",
                "profile": "claims",
                "document": "{% $input.doc %}",
            },
            {
                "id": "read-late",
                "type": "run_profile",
                "profile": "claims",
                "document": "{% $input.doc %}",
                "onTimeout": "manual",
            },
            {"id": "ok", "type": "verdict", "verdict": "approve"},
            {"id": "manual", "type": "verdict", "verdict": "refer"},
        ],
    }


@pytest.mark.parametrize(
    ("step_id", "path", "expected"),
    [
        ("plain", "refer", True),
        ("plain", "error", True),
        ("routed", "refer", False),
        ("routed", "error", True),  # onRefer does not catch an error
        ("errors-only", "refer", False),  # a refer goes to onError when no onRefer
        ("errors-only", "error", False),
        ("inner-a", "refer", True),  # the fork names nothing either
        ("inner-c", "refer", False),  # the fork routes its branches' refers
        ("inner-c", "error", False),
        ("read", "timeout", True),
        ("read-late", "timeout", False),
        ("nowhere", "refer", False),
    ],
)
def test_refers_by_default(step_id, path, expected):
    definition = WorkflowDefinition.model_validate(_refer_definition())
    assert refers_by_default(definition, step_id, path) is expected


def _final_target(states: dict, target: str) -> str:
    """Follow a branch's refer (a Fail state raising Workflow.Refer) out to where the
    enclosing fork's Catch sends it."""
    while target not in states or states[target].get("Error") == "Workflow.Refer":
        prefix = target.rsplit(".", 2)[0] if "." in target else target
        fork = prefix.split(".")[0]
        catch = next(
            c for c in states[fork]["Catch"] if c["ErrorEquals"] == ["Workflow.Refer"]
        )
        target = catch["Next"]
    return target


def _states_by_name(asl: dict) -> dict:
    out = dict(asl["States"])
    for state in asl["States"].values():
        for branch in state.get("Branches", []):
            out.update(branch["States"])
    return out


@pytest.mark.parametrize(
    "definition", [_refer_definition(), claim_definition()], ids=["refers", "claim"]
)
def test_refers_by_default_agrees_with_where_the_compiler_routes(definition):
    """Parity with the compiled ASL: a step's refer route (its route's Default), its
    error route (its error recorder's Next) and its timeout route reach the built-in
    refer, or the definition's own refer step, exactly when ``refers_by_default`` says
    so."""
    parsed = WorkflowDefinition.model_validate(definition)
    asl = compile(parsed, step_function_arn=STEP_FUNCTION_ARN, state_machine_name="x")
    assert structural_problems(asl) == []
    states = _states_by_name(asl)
    defaults = {REFER, parsed.refer} - {""}
    explicit_targets = {
        getattr(s, f, "")
        for s in _walk(parsed.steps)
        for f in ("on_refer", "on_error", "on_timeout")
    }
    assert not (defaults & explicit_targets), "the parity needs distinct targets"
    checked = 0
    for name, state in states.items():
        step_id, _, suffix = name.rpartition(".")
        if suffix == "route" and "Default" in state:
            path, target = "refer", state["Default"]
        elif suffix == "error" and state.get("Type") == "Task":
            path, target = "error", state["Next"]
        elif suffix == "timeout":
            path, target = "timeout", state["Next"]
        else:
            continue
        if "." in step_id:  # a branch-scoped name (<fork>.b<i>.…) is not a step
            continue
        reached = _final_target(states, target) in defaults
        assert reached is refers_by_default(parsed, step_id, path), (name, target)
        checked += 1
    assert checked >= 5


def _walk(steps):
    from idp_common.workflows.models import _walk as walk

    return walk(steps)


# --- the override condition: compiled ---------------------------------------------------


OVERRIDE = "{% $output.answers.approve != $input.suggested %}"


def override_definition(when: str = OVERRIDE) -> dict[str, Any]:
    data = task_definition()
    data["id"] = "review"
    data["taskTypes"]["approval"]["override"] = {"when": when}
    return data


def test_the_override_field_is_a_validated_expression():
    parsed = parse_definition(override_definition())
    assert parsed.task_types["approval"].override.when == OVERRIDE
    bad = override_definition()
    bad["taskTypes"]["approval"]["override"] = {"when": "answers.approve"}
    with pytest.raises(ValueError, match="JSONata"):
        WorkflowDefinition.model_validate(bad)
    unknown = override_definition()
    unknown["taskTypes"]["approval"]["override"]["unless"] = "{% true %}"
    with pytest.raises(ValueError):
        WorkflowDefinition.model_validate(unknown)
    states = override_definition("{% $states.input.output.answers.approve %}")
    problems = validate_definition(WorkflowDefinition.model_validate(states))
    assert any("override.when reads $states" in p for p in problems)


def test_the_published_schema_declares_the_override():
    schema = json.loads(
        (
            REPO
            / "lib/idp_common_pkg/idp_common/workflows/schemas/idp-workflow-1.schema.json"
        ).read_text()
    )
    task_type = schema["$defs"]["TaskType"]["properties"]
    assert "override" in task_type
    assert schema["$defs"]["TaskOverride"]["required"] == ["when"]


def test_an_answered_task_checks_the_override_before_it_routes():
    asl = compile(
        parse_definition(override_definition()),
        step_function_arn=STEP_FUNCTION_ARN,
        state_machine_name="x",
    )
    assert structural_problems(asl) == []
    states = asl["States"]
    assert states["ask"]["Next"] == "ask.override"
    check, failed = states["ask.override"], states["ask.override.error"]
    assert check["Next"] == failed["Next"] == "ask.route"
    assert check["Arguments"]["kind"] == failed["Arguments"]["kind"] == "task_override"
    assert check["Arguments"]["step"] == {"type": "human_task", "taskType": "approval"}
    condition = check["Arguments"]["args"]["override"]
    # $output is the answered task's result; $input the case's inputs.
    assert "$states.input.output.answers.approve != $context.inputs.suggested" in (
        condition
    )
    # The task's result passes through both states, whatever happens in them.
    assert check["Output"] == failed["Output"].replace(".result", "")
    assert check["Catch"] == [
        {
            "ErrorEquals": ["States.ALL"],
            "Next": "ask.override.error",
            "Output": "{% {'error': $states.errorOutput, 'result': $states.input} %}",
        }
    ]
    assert failed["Catch"][0]["Next"] == "ask.route"
    assert failed["Catch"][0]["Output"] == "{% $states.input.result %}"
    # No context and no identifiers travel to the check.
    assert "context" not in check["Arguments"]


def test_a_task_type_without_an_override_compiles_as_before():
    asl = compile(
        parse_definition(task_definition()),
        step_function_arn=STEP_FUNCTION_ARN,
        state_machine_name="x",
    )
    assert asl["States"]["ask"]["Next"] == "ask.route"
    assert not any(name.startswith("ask.override") for name in asl["States"])


# --- whole cases through the interpreter -------------------------------------------------


@pytest.fixture
def stack(monkeypatch):
    """A stack with a task-capable case table, the runtime, the review queues and
    policies, whose step function, document signal and Workflow API share one metrics
    recorder."""
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_REGION", raising=False)
    with mock_aws():
        resource = boto3.resource("dynamodb")
        cases = CaseStore(_cases_table(resource))
        definitions = DefinitionStore(_plain_table(resource, "workflows"))
        policies = PolicyStore(make_table(resource, "policies"))
        sfn = StubStepFunctions()
        callbacks = StubCallbacks()
        metrics, lines = recorded_metrics()
        desk = ReviewDesk(monkeypatch, cases, callbacks, {"adjusters": QUESTIONS})
        desk.signal.metrics = metrics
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
            tasks=TaskStore(cases.table),
            task_callbacks=callbacks,
            metrics=metrics,
        )
        runner = StepRunner(
            cases,
            definitions,
            policies,
            GoldenEngine().engine(),
            metrics=metrics,
            review_items=desk.items,
        )
        yield {
            "api": api,
            "sfn": sfn,
            "runner": runner,
            "callbacks": callbacks,
            "desk": desk,
            "lines": lines,
        }


def _execute(stack, workflow_id: str, inputs: dict, answer: Any = None) -> dict:
    """Start a case and run its execution; a human task's review item is submitted
    with ``answer``."""
    api, sfn, runner, callbacks = (
        stack["api"],
        stack["sfn"],
        stack["runner"],
        stack["callbacks"],
    )
    started = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": workflow_id,
            "inputs": inputs,
            "identifiers": {
                "claim_number": CLAIM_NUMBER,
                "policy_number": POLICY_NUMBER,
            },
        },
    )
    execution = sfn.executions[-1]
    asl = json.loads(sfn.machines[execution["stateMachineArn"]]["definition"])

    def invoke(resource, arguments):
        if not resource.endswith(":lambda:invoke.waitForTaskToken"):
            assert resource == STEP_FUNCTION_ARN
            return runner.run(arguments)
        waiting = runner.run(arguments["Payload"])
        started["taskId"] = waiting["output"]["taskId"]
        payload = arguments["Payload"]
        stack["desk"].answer(
            payload["caseId"], payload["stepId"], copy.deepcopy(answer)
        )
        return callbacks.sent[-1]["output"]

    machine = Machine(asl, invoke)
    started["output"] = machine.run(json.loads(execution["input"]))
    started["visited"] = machine.visited
    return started


def _approve(stack, definition: dict) -> None:
    api = stack["api"]
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    approved = api.call(
        ADMIN, "approveRevision", {"workflowId": definition["id"], "revision": 1}
    )
    assert approved["status"] == "approved"


def _no_identifier_in(lines: list[dict], *secrets: str) -> None:
    """No emitted line carries any of the case's identifiers anywhere.

    The EMF ``_aws.Timestamp`` is the emit time in epoch milliseconds, not case
    data, and a short secret such as an amount can occur inside it by chance, so
    it is left out of the search.
    """
    scrubbed = copy.deepcopy(lines)
    for line in scrubbed:
        line.get("_aws", {}).pop("Timestamp", None)
    text = json.dumps(scrubbed)
    for secret in secrets:
        assert secret and secret not in text, secret


def test_a_claim_case_counts_its_start_and_close_and_names_no_identifier(stack):
    api = stack["api"]
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    api.call(ADMIN, "approveRevision", {"ruleSetId": "hpm", "revision": 1})
    api.policies.put_policy(policy(), by={"kind": "user", "id": "x"})
    _approve(stack, claim_definition())
    case = _execute(stack, "claim", CLAIM_INPUTS)
    assert case["output"]["output"]["verdict"] == "approve"
    # Scanned first, so a call site that leaks an identifier fails here by name.
    _no_identifier_in(
        stack["lines"],
        case["caseId"],
        CLAIM_NUMBER,
        POLICY_NUMBER,
        "486",  # the verdict amount
        "Biscuit",  # a policy fact
    )
    assert emitted(stack["lines"]) == [
        ("CasesStarted", {"WorkflowId": "claim"}, 1),
        ("CasesClosed", {"WorkflowId": "claim", "Verdict": "approve"}, 1),
        ("StraightThrough", {"WorkflowId": "claim"}, 1),
        # No agent step: the runtime made no model call.
        ("CaseCostUsd", {"WorkflowId": "claim"}, 0.0),
    ]
    assert {line["StackName"] for line in stack["lines"]} == {"idp-test"}


@pytest.mark.parametrize(
    ("approve", "overridden"), [(False, True), (True, False)], ids=["differs", "agrees"]
)
def test_an_answer_the_override_condition_matches_counts_a_reviewer_override(
    stack, approve, overridden
):
    _approve(stack, override_definition())
    answer = {"approve": approve, "why": None if approve else "Not covered"}
    case = _execute(stack, "review", {"items": ITEMS, "suggested": True}, answer)
    assert "ask.override" in case["visited"]
    assert "ask.override.error" not in case["visited"]
    verdict = "approve" if approve else "decline"
    assert case["output"]["output"]["verdict"] == verdict
    names = [name for name, _, _ in emitted(stack["lines"])]
    assert names.count("ReviewerOverride") == int(overridden)
    by_name = {name: (dims, value) for name, dims, value in emitted(stack["lines"])}
    assert by_name["TasksCreated"] == (
        {"WorkflowId": "review", "TaskType": "approval"},
        1,
    )
    dims, waited = by_name["TaskWaitSeconds"]
    assert dims == {"WorkflowId": "review", "TaskType": "approval"} and waited >= 0
    if overridden:
        assert by_name["ReviewerOverride"] == (dims, 1)
    # A person took part: the case is not straight through.
    assert "StraightThrough" not in names
    assert by_name["CasesClosed"] == ({"WorkflowId": "review", "Verdict": verdict}, 1)
    _no_identifier_in(
        stack["lines"], case["caseId"], case["taskId"], CLAIM_NUMBER, "Not covered"
    )


def test_an_override_condition_that_fails_is_logged_and_the_case_goes_on(stack, caplog):
    caplog.set_level(logging.INFO, logger="idp_common.workflows")
    _approve(stack, override_definition("{% $nosuchfunction($output) %}"))
    case = _execute(
        stack, "review", {"items": ITEMS, "suggested": True}, {"approve": True}
    )
    assert "ask.override.error" in case["visited"]
    assert case["output"]["output"]["verdict"] == "approve"
    names = [name for name, _, _ in emitted(stack["lines"])]
    assert "ReviewerOverride" not in names and "CasesClosed" in names
    assert "override condition of task type approval could not be evaluated" in (
        caplog.text
    )


def test_a_non_boolean_or_unreadable_override_report_counts_nothing(stack, caplog):
    runner = stack["runner"]
    base = {"caseId": "c-none", "stepId": "ask", "kind": "task_override"}
    step = {"type": "human_task", "taskType": "approval"}
    for args in ({"override": "yes"}, {"override": True}, None):
        # The case does not exist: the report must still answer ok.
        assert runner.run({**base, "step": step, "args": args}) == {
            "status": "ok",
            "output": {},
        }
    assert stack["lines"] == []
    assert "is not a boolean" in caplog.text
    assert "the override was not counted" in caplog.text


# --- emission never breaks processing ---------------------------------------------------


def test_a_broken_emitter_and_a_broken_pricing_read_never_fail_a_case(stack, caplog):
    def broken(line: str) -> None:
        raise OSError("stdout is gone")

    failing = WorkflowMetrics(stack_name="idp", enabled=True, write=broken)
    stack["runner"].metrics = failing
    stack["api"].metrics = failing
    stack["desk"].signal.metrics = failing

    _approve(stack, override_definition())
    case = _execute(
        stack,
        "review",
        {"items": ITEMS, "suggested": True},
        {"approve": False, "why": "x"},
    )
    assert "ask.override" in case["visited"]
    assert case["output"]["output"]["verdict"] == "decline"
    closed = stack["api"].cases.get_case(case["caseId"])
    assert closed["status"] == "closed"
    # Every site tried: the start, the task, the wait, the override and the close.
    for name in ("CasesStarted", "TasksCreated", "TaskWaitSeconds", "ReviewerOverride"):
        assert f"{name} was not emitted" in caplog.text
    assert "CasesClosed was not emitted" in caplog.text


def _close_with_agent_usage(stack, pricing) -> list:
    """A case whose agent step made a model call, closed by its verdict step."""
    _approve(stack, override_definition())
    runner = stack["runner"]
    runner.pricing = pricing
    case, _ = runner.cases.start_case(
        workflow={"id": "review", "revision": 1},
        rule_set=None,
        inputs={},
        identifiers={"claim_number": CLAIM_NUMBER},
        started_by={"kind": "user", "id": "u"},
    )
    event = _agent_event()
    runner.cases.append_event(
        case["caseId"],
        "agent_output",
        actor={"kind": "system", "id": "workflow-runtime"},
        step_id="draft",
        output=event["output"],
    )
    result = runner.run(
        {
            "caseId": case["caseId"],
            "stepId": "approve",
            "kind": "verdict",
            "step": {"type": "verdict", "verdict": "approve"},
            "args": {},
            "context": {},
        }
    )
    assert result["status"] == "ok"
    assert runner.cases.get_case(case["caseId"])["status"] == "closed"
    return [entry for entry in emitted(stack["lines"]) if entry[0] == "CaseCostUsd"]


def test_a_closed_case_reports_what_its_model_calls_cost(stack):
    pricing = _pricing_map()
    reads = []

    def read():
        reads.append(1)
        return pricing

    ((_, dims, cost),) = _close_with_agent_usage(stack, read)
    assert dims == {"WorkflowId": "review"}
    assert cost == pytest.approx(case_cost_usd([_agent_event()], pricing)) and cost > 0
    assert reads == [1]


def test_a_pricing_read_that_fails_drops_the_cost_and_closes_the_case(stack, caplog):
    def unreachable():
        raise RuntimeError("the configuration table is unreachable")

    assert _close_with_agent_usage(stack, unreachable) == []
    assert "workflow case cost was not computed" in caplog.text
    names = [name for name, _, _ in emitted(stack["lines"])]
    assert "CasesClosed" in names
