# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""compileRevision, activateRevision (and approveRevision, their deprecated alias),
retireRevision and startCase on an approved revision, with a stub Step Functions client
and a stub decision engine."""

import json

import boto3
import pytest
from moto import mock_aws

from idp_common.decision_tables.kie import KieEngine
from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.definitions import DefinitionConflict, DefinitionStore
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.runtime import StateMachines

from .workflow_fixtures import (
    ARN_PREFIX,
    CLAIM_INPUTS,
    STEP_FUNCTION_ARN,
    GoldenEngine,
    StubStepFunctions,
    claim_definition,
    make_table,
    rule_set,
)

pytestmark = pytest.mark.unit

ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))
DESIGNER = wf.Principal("service", "aws:1:designer", roles=frozenset({"designer"}))
LOG_GROUP = "arn:aws-test:logs:us-east-1:111122223333:log-group:/aws/vendedlogs/states/idp-workflows:*"


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb")
        sfn = StubStepFunctions()
        api = wf.Api(
            cases=CaseStore(make_table(resource, "cases", gsi=True)),
            definitions=DefinitionStore(make_table(resource, "workflows")),
            policies=PolicyStore(make_table(resource, "policies")),
            state_machines=StateMachines(
                client=sfn,
                stack_name="idp",
                arn_prefix=ARN_PREFIX,
                role_arn="arn:aws-test:iam::111122223333:role/wf",
                step_function_arn=STEP_FUNCTION_ARN,
                log_group_arn=LOG_GROUP,
                tracing=True,
            ),
            engine=GoldenEngine().engine(),
        )
        yield api, sfn


def _draft(api, definition=None, who=AUTHOR):
    return api.call(
        who, "putWorkflowDraft", {"definition": definition or claim_definition()}
    )


def _approve(api, revision=1):
    return api.call(
        ADMIN, "approveRevision", {"workflowId": "claim", "revision": revision}
    )


def _compile(api, revision=1, who=AUTHOR, **target):
    target = target or {"workflowId": "claim"}
    return api.call(who, "compileRevision", {**target, "revision": revision})


def _activate(api, revision=1, **target):
    target = target or {"workflowId": "claim"}
    return api.call(ADMIN, "activateRevision", {**target, "revision": revision})


def _revision(api, revision=1, **target):
    target = target or {"workflowId": "claim"}
    return api.call(AUTHOR, "getWorkflowRevision", {**target, "revision": revision})


def test_approval_creates_the_state_machine_and_makes_the_revision_live(world):
    api, sfn = world
    _draft(api)
    approved = _approve(api)
    arn = ARN_PREFIX + "idp-wf-claim-r1"
    assert approved["status"] == "approved"
    assert approved["stateMachineArn"] == arn
    assert approved["approver"] == ADMIN.actor() and approved["approvedAt"]
    machine = sfn.machines[arn]
    assert machine["type"] == "STANDARD"
    assert machine["roleArn"] == "arn:aws-test:iam::111122223333:role/wf"
    assert machine["loggingConfiguration"] == {
        "level": "ERROR",
        "includeExecutionData": False,
        "destinations": [{"cloudWatchLogsLogGroup": {"logGroupArn": LOG_GROUP}}],
    }
    assert machine["tracingConfiguration"] == {"enabled": True}
    assert {"key": "idp:workflow", "value": "claim"} in machine["tags"]
    assert json.loads(machine["definition"])["QueryLanguage"] == "JSONata"
    workflow = api.call(AUTHOR, "getWorkflow", {"workflowId": "claim"})
    assert (workflow["liveRevision"], workflow["draftRevision"]) == (1, None)


def test_a_revision_is_approved_once(world):
    api, _ = world
    _draft(api)
    _approve(api)
    with pytest.raises(wf.Conflict, match="only a draft"):
        _approve(api)


def test_a_new_draft_does_not_change_the_live_revision_until_approved(world):
    api, sfn = world
    _draft(api)
    _approve(api)
    second = _draft(api)
    assert second["revision"] == 2
    workflow = api.call(AUTHOR, "getWorkflow", {"workflowId": "claim"})
    assert (workflow["liveRevision"], workflow["draftRevision"]) == (1, 2)
    _approve(api, 2)
    assert api.definitions.get_revision("workflow", "claim", 1)["status"] == "approved"
    assert set(sfn.machines) == {
        ARN_PREFIX + "idp-wf-claim-r1",
        ARN_PREFIX + "idp-wf-claim-r2",
    }


def test_a_leftover_state_machine_is_updated_not_duplicated(world):
    api, sfn = world
    _draft(api)
    name = "idp-wf-claim-r1"
    sfn.machines[ARN_PREFIX + name] = {"definition": "{}", "roleArn": "old"}
    _approve(api)
    assert sfn.calls == ["describe", "update"]
    assert (
        json.loads(sfn.machines[ARN_PREFIX + name]["definition"])["StartAt"] == "Start"
    )


# --- compile -----------------------------------------------------------------------


def test_compiling_a_draft_builds_its_state_machine_and_changes_nothing_else(world):
    api, sfn = world
    _draft(api)
    out = _compile(api, who=DESIGNER)
    compiled = out["compiled"]
    assert (compiled["status"], compiled["errors"], compiled["warnings"]) == (
        "ok",
        [],
        [],
    )
    assert compiled["by"] == DESIGNER.actor() and compiled["at"]
    arn = ARN_PREFIX + "idp-wf-claim-r1"
    assert out["stateMachineArn"] == arn and list(sfn.machines) == [arn]
    assert (out["status"], out["activated"]) == ("draft", None)
    workflow = api.call(AUTHOR, "getWorkflow", {"workflowId": "claim"})
    assert (workflow["liveRevision"], workflow["draftRevision"]) == (None, 1)
    # Again: the same result, recorded again, and the state machine left as it is.
    sfn.calls.clear()
    again = _compile(api)["compiled"]
    assert again["status"] == "ok" and sfn.calls == ["describe"]
    assert _revision(api)["compiled"] == again
    # A compile with errors leaves the revision with no state machine to go live on.
    api.state_machines.stack_name = "s" * 70
    failed = _compile(api)
    assert failed["compiled"]["status"] == "error" and failed["stateMachineArn"] is None


def test_a_step_reached_only_as_the_refer_step_is_reached(world):
    api, _ = world
    definition = claim_definition()
    definition["refer"] = "manual"
    definition["steps"].insert(-1, {"id": "manual", "type": "verdict", "verdict": "x"})
    _draft(api, definition)
    assert _compile(api)["compiled"]["errors"] == []


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: d["steps"][2].update(default="nowhere"), "ref.unknown_step"),
        (lambda d: d["steps"][0].update(type="nope"), "schema.discriminator"),
        (
            lambda d: d["steps"].append(
                {"id": "tail", "type": "accumulate", "deltas": "{% {} %}"}
            ),
            "flow.no_end",
        ),
        (
            lambda d: d["steps"].insert(
                1,
                {
                    "id": "ask",
                    "type": "collect_set",
                    "correlateBy": "claim_number",
                    "model": "ruleset:claim-assessment",
                    "decision": "complete",
                },
            ),
            "step.unshipped",
        ),
        # Nothing leads to it: the step before it is a verdict, and no step names it.
        (
            lambda d: d["steps"].insert(
                -1, {"id": "spare", "type": "verdict", "verdict": "x"}
            ),
            "flow.unreachable",
        ),
        (lambda d: d.update(id="w" * 64), "machine.compile"),
    ],
)
def test_a_compile_records_what_stops_the_revision_running(world, mutate, code):
    api, sfn = world
    api.state_machines.stack_name = "a-long-stack-name"
    definition = claim_definition()
    mutate(definition)
    target = {"workflowId": _draft(api, definition)["id"]}
    compiled = _compile(api, **target)["compiled"]
    assert compiled["status"] == "error"
    assert code in [error["code"] for error in compiled["errors"]]
    assert sfn.machines == {}
    with pytest.raises(wf.Conflict, match="did not compile"):
        _activate(api, **target)
    assert _revision(api, **target)["status"] == "draft"


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (
            {
                "code": "COMPILE_FAILED",
                "message": "the models do not compile: claim-assessment: Unknown "
                "variable 'Parameters.deductible_annual'",
            },
            "COMPILE_FAILED: the models do not compile: claim-assessment: Unknown "
            "variable",
        ),
        (
            {
                "code": "MODEL_REFUSED",
                "message": "a model names code or is not DMN",
                "findings": [
                    {
                        "model": "claim-assessment",
                        "code": "EXTERNAL_FUNCTION",
                        "detail": "java",
                    }
                ],
            },
            "MODEL_REFUSED: a model names code or is not DMN; claim-assessment "
            "EXTERNAL_FUNCTION java",
        ),
    ],
)
def test_a_model_the_engine_refuses_stops_a_compile(world, error, said):
    api, _ = world
    requests = []

    def refuse(request):
        requests.append(request)
        return {"ok": False, "error": error}

    api.engine = KieEngine(invoke=refuse)
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    (refusal,) = _compile(api, ruleSetId="hpm")["compiled"]["errors"]
    assert refusal["code"] == "engine." + error["code"]
    assert refusal["path"] == "/dmn"
    assert said in refusal["message"]
    # The engine compiled the rule set's models and evaluated nothing.
    assert [(r["action"], [m["name"] for m in r["models"]]) for r in requests] == [
        ("validate", ["claim-assessment"])
    ]


def test_the_engine_compiles_only_models_the_guard_accepts(world):
    api, _ = world
    requests = []
    api.engine = KieEngine(invoke=lambda r: requests.append(r) or {"ok": True})
    _draft(api)  # a workflow with no models of its own: nothing to compile
    assert _compile(api)["compiled"]["status"] == "ok"
    refused = rule_set()
    refused["dmn"]["claim-assessment"] = (
        '<!DOCTYPE d [<!ENTITY e "x">]><definitions name="d"/>'
    )
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": refused})
    errors = _compile(api, ruleSetId="hpm")["compiled"]["errors"]
    assert [e["code"] for e in errors] == ["dmn.DTD_REFUSED"]
    assert requests == []  # the guard refused the model: the engine was not asked


def test_a_compile_needs_the_runtime_and_the_engine(world):
    api, _ = world
    _draft(api)
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    runtime, api.state_machines = api.state_machines, None
    with pytest.raises(wf.UnknownOperation, match="workflow runtime"):
        _compile(api)
    api.state_machines, api.engine = runtime, None
    with pytest.raises(wf.UnknownOperation, match="decision engine"):
        _compile(api, ruleSetId="hpm")
    assert _revision(api, ruleSetId="hpm")["compiled"] is None


def test_step_functions_refusing_the_machine_is_a_compile_error(world):
    api, sfn = world
    _draft(api)

    def refuse(**kwargs):
        raise sfn._error("InvalidDefinition", "CreateStateMachine")

    sfn.create_state_machine = refuse
    (error,) = _compile(api)["compiled"]["errors"]
    assert error["code"] == "machine.refused"
    assert error["message"].startswith(
        "Step Functions refused the state machine: InvalidDefinition"
    )


def test_a_warning_does_not_stop_a_compile(world):
    api, sfn = world
    definition = claim_definition()
    definition["requires"] = {"terms": {"reimbursement_rate": "percent"}}
    _draft(api, definition)
    compiled = _compile(api)["compiled"]
    assert (compiled["status"], compiled["errors"]) == ("ok", [])
    # No calibration case pairs it with a rule set, so nothing checked its requires.
    assert compiled["warnings"] == [
        {
            "code": "requires.unchecked",
            "message": "workflow claim requires terms or decisions, and no calibration "
            "case pairs it with a live rule set, so they were not checked",
        }
    ]
    assert list(sfn.machines) == [ARN_PREFIX + "idp-wf-claim-r1"]
    assert _activate(api)["status"] == "approved"


def test_a_draft_saved_while_it_compiles_is_not_recorded_as_compiled(world):
    api, _ = world
    _draft(api)
    ensure = api.state_machines.ensure

    def ensure_then_save(*args, **kwargs):
        arn = ensure(*args, **kwargs)
        _draft(api)  # an author saves the draft again meanwhile
        return arn

    api.state_machines.ensure = ensure_then_save
    with pytest.raises(wf.Conflict, match="changed while it was compiled"):
        _compile(api)
    assert _revision(api)["compiled"] is None


def test_only_a_draft_is_compiled_or_activated(world):
    api, _ = world
    _draft(api)
    _compile(api)
    _activate(api)
    with pytest.raises(wf.Conflict, match="is approved; only a draft is compiled"):
        _compile(api)
    with pytest.raises(wf.Conflict, match="is approved; only a draft is activated"):
        _activate(api)


# --- activate ------------------------------------------------------------------------


def test_activation_needs_a_compile_of_the_draft_as_it_is(world):
    api, sfn = world
    _draft(api)
    with pytest.raises(wf.Conflict, match="is not compiled"):
        _activate(api)
    _compile(api)
    # Saved again, as an editor does: the draft's compile no longer describes it.
    _draft(api)
    assert _revision(api)["compiled"] is None
    with pytest.raises(wf.Conflict, match="is not compiled"):
        _activate(api)
    compiled = _compile(api)["compiled"]
    sfn.calls.clear()
    activated = _activate(api)
    assert sfn.calls == []  # the compile built the state machine; activation reuses it
    assert activated["status"] == "approved"
    assert activated["stateMachineArn"] == ARN_PREFIX + "idp-wf-claim-r1"
    record = activated["activated"]
    assert (record["at"], record["by"]) == (activated["approvedAt"], ADMIN.actor())
    assert record["checks"] == {
        "compiled": compiled,
        "tests": {"status": "not run", "setVersion": 0},
    }
    assert _revision(api)["activated"] == record
    workflow = api.call(AUTHOR, "getWorkflow", {"workflowId": "claim"})
    assert (workflow["liveRevision"], workflow["draftRevision"]) == (1, None)


def test_approve_revision_compiles_when_needed_then_activates(world):
    api, sfn = world
    _draft(api)
    approved = _approve(api)
    assert approved["status"] == "approved"
    assert approved["compiled"]["status"] == "ok"
    assert approved["activated"]["checks"]["compiled"] == approved["compiled"]
    # A draft that has a compile result is activated as it is: not compiled again.
    _draft(api)
    _compile(api, 2)
    sfn.calls.clear()
    assert _approve(api, 2)["status"] == "approved" and sfn.calls == []
    broken = claim_definition()
    broken["steps"][2]["default"] = "nowhere"
    _draft(api, broken)
    _compile(api, 3)
    with pytest.raises(wf.Conflict, match="revision 3 of claim did not compile"):
        _approve(api, 3)


def test_a_designer_revision_is_approved_without_calibration(world):
    api, sfn = world
    _draft(api, who=DESIGNER)
    assert _approve(api)["status"] == "approved"
    assert list(sfn.machines) == [ARN_PREFIX + "idp-wf-claim-r1"]


def test_two_approvals_cannot_both_win(world):
    api, _ = world
    draft = _draft(api)
    with pytest.raises(DefinitionConflict):
        api.definitions.approve(
            "workflow", "claim", 1, approver=ADMIN.actor(), expected_updated_at="stale"
        )
    api.definitions.approve(
        "workflow",
        "claim",
        1,
        approver=ADMIN.actor(),
        expected_updated_at=draft["updatedAt"],
    )
    with pytest.raises(DefinitionConflict):
        api.definitions.approve(
            "workflow",
            "claim",
            1,
            approver=ADMIN.actor(),
            expected_updated_at=draft["updatedAt"],
        )


def test_a_rule_set_is_approved_without_a_state_machine(world):
    api, sfn = world
    api.state_machines = None
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": rule_set()})
    out = api.call(ADMIN, "approveRevision", {"ruleSetId": "hpm", "revision": 1})
    assert out["status"] == "approved" and out["stateMachineArn"] is None
    _draft(api)
    with pytest.raises(wf.UnknownOperation, match="runtime"):
        _approve(api)


def test_retiring_the_live_revision_stops_new_cases(world):
    api, _ = world
    _draft(api)
    _approve(api)
    with pytest.raises(wf.NotFound):
        api.call(ADMIN, "retireRevision", {"workflowId": "claim", "revision": 2})
    _draft(api)
    with pytest.raises(wf.Conflict, match="only an approved"):
        api.call(ADMIN, "retireRevision", {"workflowId": "claim", "revision": 2})
    retired = api.call(ADMIN, "retireRevision", {"workflowId": "claim", "revision": 1})
    assert retired["status"] == "retired" and retired["retiredAt"]
    assert (
        api.call(AUTHOR, "getWorkflow", {"workflowId": "claim"})["liveRevision"] is None
    )
    with pytest.raises(wf.Conflict, match="no approved revision"):
        api.call(AUTHOR, "startCase", {"workflowId": "claim", "inputs": CLAIM_INPUTS})
    with pytest.raises(wf.Conflict, match="retired"):
        api.call(
            AUTHOR,
            "startCase",
            {"workflowId": "claim", "revision": 1, "inputs": CLAIM_INPUTS},
        )
    with pytest.raises(wf.Unauthorized):
        api.call(AUTHOR, "retireRevision", {"workflowId": "claim", "revision": 1})


def test_a_case_on_an_approved_revision_starts_its_execution(world):
    api, sfn = world
    _draft(api)
    _approve(api)
    args = {"workflowId": "claim", "inputs": CLAIM_INPUTS, "idempotencyKey": "k"}
    case = api.call(AUTHOR, "startCase", args)
    assert case["status"] == "running"
    (execution,) = sfn.executions
    assert execution["name"] == case["caseId"]
    assert execution["stateMachineArn"] == ARN_PREFIX + "idp-wf-claim-r1"
    payload = json.loads(execution["input"])
    assert payload["caseId"] == case["caseId"]
    assert payload["inputs"] == CLAIM_INPUTS
    assert payload["workflow"] == {"id": "claim", "revision": 1, "name": "Claim"}
    assert payload["policy"] is None and payload["decisions"] == {}
    assert case["executionArn"].endswith(":" + case["caseId"])
    again = api.call(AUTHOR, "startCase", args)
    assert again["created"] is False and len(sfn.executions) == 1


def test_a_case_whose_execution_cannot_start_is_failed_not_left_running(world):
    api, sfn = world
    _draft(api)
    _approve(api)
    sfn.fail_start = "ExecutionLimitExceeded"
    case = api.call(
        AUTHOR, "startCase", {"workflowId": "claim", "inputs": CLAIM_INPUTS}
    )
    assert case["status"] == "failed"
    events = api.call(AUTHOR, "getCase", {"caseId": case["caseId"]})["events"]
    assert events[-1]["type"] == "error"
    assert events[-1]["output"]["code"] == "ExecutionLimitExceeded"


def test_a_test_case_on_a_draft_does_not_execute(world):
    api, sfn = world
    _draft(api)
    case = api.call(
        AUTHOR,
        "startCase",
        {"workflowId": "claim", "test": True, "inputs": CLAIM_INPUTS},
    )
    assert case["status"] == "running" and sfn.executions == []
