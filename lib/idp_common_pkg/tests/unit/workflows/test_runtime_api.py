# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""approveRevision, retireRevision and startCase on an approved revision, with a stub
Step Functions client."""

import json

import boto3
import pytest
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore
from idp_common.workflows.definitions import DefinitionConflict, DefinitionStore
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.runtime import StateMachines

from .workflow_fixtures import (
    ARN_PREFIX,
    CLAIM_INPUTS,
    STEP_FUNCTION_ARN,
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


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda d: d["steps"][2].update(default="nowhere"), "has problems"),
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
            "collect_set",
        ),
        (lambda d: d.update(id="w" * 64), "80"),
    ],
)
def test_approval_refuses_what_cannot_run(world, mutate, needle):
    api, sfn = world
    api.state_machines.stack_name = "a-long-stack-name"
    definition = claim_definition()
    mutate(definition)
    draft = _draft(api, definition)
    with pytest.raises(wf.Conflict, match=needle):
        api.call(ADMIN, "approveRevision", {"workflowId": draft["id"], "revision": 1})
    assert sfn.machines == {}
    assert api.definitions.get_revision("workflow", draft["id"], 1)["status"] == "draft"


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
