# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The case store, replay, the definition store and the Workflow API's authorization."""

from decimal import Decimal
from typing import Any

import boto3
import pytest
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseError, CaseStore, fold
from idp_common.workflows.definitions import DefinitionStore, flatten_steps

pytestmark = pytest.mark.unit

ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))
VIEWER = wf.Principal("user", "sub-viewer", frozenset({"Viewer"}))
REVIEWER = wf.Principal("user", "sub-reviewer", frozenset({"Reviewer"}))
STARTER = wf.Principal(
    "service", "aws:111122223333:pack-role", roles=frozenset({"case-starter"})
)
OTHER_STARTER = wf.Principal(
    "service", "aws:111122223333:other-role", roles=frozenset({"case-starter"})
)
DESIGNER = wf.Principal(
    "service", "aws:111122223333:designer-role", roles=frozenset({"designer"})
)


def _table(resource, name, gsi=False):
    kwargs: dict[str, Any] = dict(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    if gsi:
        kwargs["AttributeDefinitions"] += [
            {"AttributeName": "wfIndexPk", "AttributeType": "S"},
            {"AttributeName": "wfIndexSk", "AttributeType": "S"},
            {"AttributeName": "allIndexPk", "AttributeType": "S"},
        ]
        kwargs["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "WorkflowCases",
                "KeySchema": [
                    {"AttributeName": "wfIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
            {
                "IndexName": "AllCases",
                "KeySchema": [
                    {"AttributeName": "allIndexPk", "KeyType": "HASH"},
                    {"AttributeName": "wfIndexSk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "KEYS_ONLY"},
            },
        ]
    return resource.create_table(**kwargs)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        resource = boto3.resource("dynamodb")
        yield wf.Api(
            cases=CaseStore(_table(resource, "cases", gsi=True)),
            definitions=DefinitionStore(_table(resource, "workflows")),
        )


def _definition(**overrides):
    data = {
        "schema": "idp-workflow/1",
        "id": "pet-reimbursement",
        "name": "Pet reimbursement",
        "input": {
            "schema": {
                "type": "object",
                "required": ["policy_number"],
                "properties": {"policy_number": {"type": "string"}},
            }
        },
        "steps": [
            {
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "big",
                        "when": "{% $context.inputs.amount > 1000 %}",
                        "then": "refer",
                    }
                ],
                "default": "approve",
            },
            {"id": "refer", "type": "verdict", "verdict": "refer"},
            {"id": "approve", "type": "verdict", "verdict": "approve"},
        ],
    }
    data.update(overrides)
    return data


def _draft(api, who=AUTHOR, **overrides):
    return api.call(who, "putWorkflowDraft", {"definition": _definition(**overrides)})


# --- replay ------------------------------------------------------------------------


def test_fold_is_the_same_at_every_prefix_as_replaying_that_prefix(api):
    _draft(api)
    started = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "pet-reimbursement",
            "test": True,
            "inputs": {"policy_number": "HPM-1"},
            "identifiers": {"claim_number": "CLM-1"},
        },
    )
    case_id = started["caseId"]
    store = api.cases
    actor = {"kind": "system", "id": "runtime"}
    store.append_event(
        case_id,
        "document_submitted",
        actor=actor,
        step_id="read-bill",
        output={"key": "workflows/x/bill.pdf", "class": "invoice"},
    )
    store.append_event(
        case_id,
        "document_result",
        actor=actor,
        step_id="read-bill",
        output={
            "key": "workflows/x/bill.pdf",
            "status": "COMPLETED",
            "facts": {"total": Decimal("640.00")},
        },
    )
    store.append_event(
        case_id,
        "decision_evaluated",
        actor=actor,
        step_id="assess",
        output={"outputs": {"Payable amount": Decimal("486")}, "outcome": "ok"},
    )
    store.append_event(
        case_id,
        "context_exported",
        actor=actor,
        step_id="assess",
        output={"values": {"assessment": {"amount": "486.00"}}},
    )
    events = store.events(case_id)
    assert [e["seq"] for e in events] == [1, 2, 3, 4, 5]
    for n in range(1, len(events) + 1):
        assert fold(events, at_seq=n) == store.case_state(case_id, at_seq=n)["context"]
        assert fold(events[:n]) == fold(events, at_seq=n)
    final = fold(events)
    assert final["inputs"] == {"policy_number": "HPM-1"}
    assert final["documents"][0]["status"] == "COMPLETED"
    assert final["facts"]["read-bill"]["total"] == Decimal("640.00")
    assert final["decisions"]["assess"]["Payable amount"] == Decimal("486")
    assert final["assessment"] == {"amount": "486.00"}
    assert fold(events, at_seq=2)["decisions"] == {}


def test_an_event_slot_is_written_once(api):
    _draft(api)
    case_id = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "pet-reimbursement",
            "test": True,
            "inputs": {"policy_number": "HPM-1"},
        },
    )["caseId"]
    from botocore.exceptions import ClientError

    with pytest.raises(ClientError):
        api.cases.table.put_item(
            Item={
                "PK": f"CASE#{case_id}",
                "SK": "EV#00000001",
                "seq": 1,
                "type": "error",
            },
            ConditionExpression="attribute_not_exists(SK)",
        )


def test_an_export_cannot_overwrite_the_case_identity():
    events = [
        {
            "seq": 1,
            "type": "case_started",
            "output": {"caseId": "c-1", "workflow": {"id": "w"}},
        },
        {"seq": 2, "type": "context_exported", "output": {"values": {"caseId": "c-2"}}},
    ]
    with pytest.raises(CaseError, match="reserved"):
        fold(events)


def test_an_unknown_event_type_is_refused():
    with pytest.raises(CaseError, match="unknown type"):
        fold([{"seq": 1, "type": "teleported"}])


def test_a_float_never_reaches_the_store(api):
    _draft(api)
    case_id = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "pet-reimbursement",
            "test": True,
            "inputs": {"policy_number": "HPM-1"},
        },
    )["caseId"]
    with pytest.raises(CaseError, match="float"):
        api.cases.append_event(
            case_id,
            "verdict",
            actor={"kind": "system", "id": "x"},
            output={"amount": 486.0},
        )


@pytest.mark.parametrize(
    ("identifiers", "summary"),
    [
        (
            {"claim_number": "CLM-SECRET-9", "policy_number": "HPM-SECRET-1"},
            "Claim CLM-SECRET-9 received for policy HPM-SECRET-1",
        ),
        ({"claim_number": "CLM-SECRET-9"}, "Claim CLM-SECRET-9 received"),
        ({"policy_number": "HPM-SECRET-1"}, "Case for policy HPM-SECRET-1 started"),
        ({"order": "ORD-SECRET-3"}, "Pet reimbursement case started"),
    ],
)
def test_the_case_started_summary_is_plain_language_and_never_logged(
    api, caplog, identifiers, summary
):
    """A summary may name the claim and policy, because it is shown only to callers who
    may read the case; it must still never reach a log record."""
    import logging

    _draft(api)
    with caplog.at_level(logging.DEBUG):
        case = api.call(
            AUTHOR,
            "startCase",
            {
                "workflowId": "pet-reimbursement",
                "test": True,
                "inputs": {"policy_number": "x"},
                "identifiers": identifiers,
            },
        )
        got = api.call(AUTHOR, "getCase", {"caseId": case["caseId"]})
    assert got["events"][0]["summary"] == summary
    assert got["events"][0]["output"]["workflow"]["name"] == "Pet reimbursement"
    # The SDK's own wire logging (botocore at DEBUG) is not this code's; every other
    # record is.
    logged = "\n".join(
        r.getMessage()
        for r in caplog.records
        if not r.name.startswith(("botocore", "boto3", "urllib3", "moto"))
    )
    assert caplog.records
    for value in identifiers.values():
        assert value not in logged


def test_a_case_started_summary_falls_back_to_the_workflow_id():
    from idp_common.workflows.cases import summarize

    event = {"type": "case_started", "output": {"workflow": {"id": "wf-1"}}}
    assert summarize(event) == "wf-1 case started"


@pytest.mark.parametrize(
    ("identifiers", "title"),
    [
        ({"region": "west", "order_number": "1042"}, "Order number 1042 · Region west"),
        # The end of the id tells cases apart; its start is when the case began.
        ({}, "Case 9f8e7d6c"),
        (None, "Case 9f8e7d6c"),
    ],
)
def test_a_case_is_titled_by_its_identifiers_in_words_by_name(identifiers, title):
    from idp_common.workflows.cases import case_title

    case = {"caseId": "c-0193a5b2c4d50000009f8e7d6c", "identifiers": identifiers}
    assert case_title(case) == title


# --- definitions ---------------------------------------------------------------------


def test_a_draft_is_replaced_in_place_and_carries_its_report(api):
    first = _draft(api)
    second = api.call(
        AUTHOR,
        "putWorkflowDraft",
        {"definition": _definition(name="v2"), "report": {"clauseMap": [1, 2]}},
    )
    assert first["revision"] == second["revision"] == 1
    assert second["updatedAt"] >= first["updatedAt"]
    rev = api.call(VIEWER, "getWorkflowRevision", {"workflowId": "pet-reimbursement"})
    assert rev["report"] == {"clauseMap": [1, 2]}
    assert rev["definition"]["name"] == "v2"
    assert [s["id"] for s in rev["steps"]] == ["route", "refer", "approve"]


def test_a_draft_with_problems_is_stored_with_them(api):
    bad = _definition()
    bad["steps"][0]["default"] = "nowhere"
    out = api.call(AUTHOR, "putWorkflowDraft", {"definition": bad})
    assert any("nowhere" in p for p in out["problems"])
    assert (
        api.call(AUTHOR, "validateDraft", {"definition": bad})["problems"]
        == out["problems"]
    )


def test_validate_draft_and_a_stored_draft_address_each_problem(api):
    bad = _definition()
    bad["steps"][0]["default"] = "nowhere"
    checked = api.call(AUTHOR, "validateDraft", {"definition": bad})
    assert checked["issues"] == [
        {
            "path": "/steps/0/default",
            "code": "ref.unknown_step",
            "message": checked["problems"][0],
            "stepId": "route",
        }
    ]
    assert checked["decisionModels"] == {}
    stored = api.call(AUTHOR, "putWorkflowDraft", {"definition": bad})
    assert stored["issues"] == checked["issues"]
    # A revision read carries problems only: issues are not stored.
    rev = api.call(VIEWER, "getWorkflowRevision", {"workflowId": "pet-reimbursement"})
    assert rev["problems"] == checked["problems"]
    assert "issues" not in rev


def test_validate_draft_describes_a_rule_sets_models_even_with_schema_problems(api):
    from .workflow_fixtures import rule_set

    data = rule_set()
    data["dmn"]["broken"] = "<not xml"
    del data["policyForm"]
    checked = api.call(AUTHOR, "validateDraft", {"ruleSet": data})
    assert [(i["path"], i["code"]) for i in checked["issues"]] == [
        ("/policyForm", "schema.required")
    ]
    models = checked["decisionModels"]
    assert models["broken"] == {"decisions": []}
    payable = {d["name"]: d for d in models["claim-assessment"]["decisions"]}
    assert [i["name"] for i in payable["Deductible applied"]["inputs"]] == [
        "Billed amount",
        "Deductible remaining",
    ]


def test_flattened_steps_list_every_transfer():
    steps = flatten_steps(_definition())
    assert steps[0] == {
        "id": "route",
        "kind": "switch",
        "title": "route",
        "next": ["refer", "approve"],
        "cases": [{"name": "big", "then": "refer"}],
        "default": "approve",
        "cite": [],
        "parent": "",
        "branch": "",
    }
    assert steps[1]["next"] == []


# --- cases ---------------------------------------------------------------------------


def test_a_case_needs_an_approved_revision_unless_it_is_a_test(api):
    _draft(api)
    with pytest.raises(wf.Conflict, match="no approved revision"):
        api.call(
            AUTHOR,
            "startCase",
            {"workflowId": "pet-reimbursement", "inputs": {"policy_number": "x"}},
        )
    assert (
        api.call(
            AUTHOR,
            "startCase",
            {
                "workflowId": "pet-reimbursement",
                "test": True,
                "inputs": {"policy_number": "x"},
            },
        )["status"]
        == "running"
    )


def test_inputs_are_validated_against_the_input_schema(api):
    _draft(api)
    with pytest.raises(wf.BadRequest, match="policy_number"):
        api.call(
            AUTHOR,
            "startCase",
            {"workflowId": "pet-reimbursement", "test": True, "inputs": {}},
        )


def test_a_draft_with_problems_cannot_run(api):
    bad = _definition()
    bad["steps"][0]["default"] = "nowhere"
    api.call(AUTHOR, "putWorkflowDraft", {"definition": bad})
    with pytest.raises(wf.Conflict, match="problems"):
        api.call(
            AUTHOR,
            "startCase",
            {
                "workflowId": "pet-reimbursement",
                "test": True,
                "inputs": {"policy_number": "x"},
            },
        )


def test_an_idempotency_key_returns_the_first_case_to_its_owner_only(api):
    _draft(api)
    _approve(api)
    args = {
        "workflowId": "pet-reimbursement",
        "inputs": {"policy_number": "x"},
        "idempotencyKey": "k-1",
    }
    first = api.call(STARTER, "startCase", args)
    again = api.call(STARTER, "startCase", args)
    assert (first["created"], again["created"], again["caseId"]) == (
        True,
        False,
        first["caseId"],
    )
    with pytest.raises(wf.BadRequest, match="another caller"):
        api.call(OTHER_STARTER, "startCase", args)


def _approve(api):
    """Approval ships in a later slice; mark the draft approved directly for these tests."""
    table = api.definitions.table
    table.update_item(
        Key={"PK": "WF#pet-reimbursement", "SK": "REV#00000001"},
        UpdateExpression="SET #s = :a",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":a": "approved"},
    )
    table.update_item(
        Key={"PK": "WF#pet-reimbursement", "SK": "META"},
        UpdateExpression="SET liveRevision = :r REMOVE draftRevision",
        ExpressionAttributeValues={":r": 1},
    )


def test_list_and_search_find_cases_and_page_with_caller_bound_tokens(api):
    _draft(api)
    ids = [
        api.call(
            AUTHOR,
            "startCase",
            {
                "workflowId": "pet-reimbursement",
                "test": True,
                "inputs": {"policy_number": "x"},
                "identifiers": {"claim_number": f"C-{n}"},
            },
        )["caseId"]
        for n in range(3)
    ]
    page = api.call(
        AUTHOR,
        "listCases",
        {"workflowId": "pet-reimbursement", "limit": 2, "includeTest": True},
    )
    assert len(page["items"]) == 2 and page["nextToken"]
    rest = api.call(
        AUTHOR,
        "listCases",
        {
            "workflowId": "pet-reimbursement",
            "nextToken": page["nextToken"],
            "includeTest": True,
        },
    )
    assert {c["caseId"] for c in page["items"] + rest["items"]} == set(ids)
    with pytest.raises(wf.BadRequest, match="another caller"):
        api.call(
            ADMIN,
            "listCases",
            {"workflowId": "pet-reimbursement", "nextToken": page["nextToken"]},
        )
    found = api.call(
        AUTHOR,
        "searchCases",
        {"identifier": "claim_number", "value": "C-1", "includeTest": True},
    )
    assert [c["caseId"] for c in found["items"]] == [ids[1]]


# --- authorization: both directions ----------------------------------------------------


@pytest.mark.parametrize(
    ("principal", "op", "allowed"),
    [
        (VIEWER, "listWorkflows", True),
        (VIEWER, "putWorkflowDraft", False),
        (REVIEWER, "listWorkflows", False),
        (DESIGNER, "putWorkflowDraft", True),
        (DESIGNER, "startCase", False),
        (STARTER, "putWorkflowDraft", False),
        (STARTER, "listCases", False),
        (DESIGNER, "approveRevision", False),
        (ADMIN, "approveRevision", True),
        (DESIGNER, "compileRevision", True),
        (VIEWER, "compileRevision", False),
        (DESIGNER, "activateRevision", False),
        (AUTHOR, "activateRevision", False),
        (ADMIN, "activateRevision", True),
        (
            wf.Principal(
                "service",
                "aws:1:r",
                roles=frozenset(
                    {
                        "designer",
                        "case-starter",
                        "verdict-confirmer",
                        "policy-librarian",
                    }
                ),
            ),
            "approveRevision",
            False,
        ),
    ],
)
def test_the_operation_layer_admits_exactly_its_groups_and_roles(
    api, principal, op, allowed
):
    op_def = api.operations[op]
    if allowed:
        api._authorize(principal, op_def)
    else:
        with pytest.raises(wf.Unauthorized):
            api._authorize(principal, op_def)


def test_a_case_starter_reads_only_its_own_cases(api):
    _draft(api)
    _approve(api)
    mine = api.call(
        STARTER,
        "startCase",
        {"workflowId": "pet-reimbursement", "inputs": {"policy_number": "x"}},
    )
    assert (
        api.call(STARTER, "getCase", {"caseId": mine["caseId"]})["caseId"]
        == mine["caseId"]
    )
    for op in ("getCase", "getCaseState"):
        with pytest.raises(wf.NotFound):
            api.call(OTHER_STARTER, op, {"caseId": mine["caseId"]})
    # A person with a reading group sees it.
    assert (
        api.call(VIEWER, "getCase", {"caseId": mine["caseId"]})["caseId"]
        == mine["caseId"]
    )


def test_a_viewer_does_not_see_test_cases(api):
    _draft(api)
    case = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "pet-reimbursement",
            "test": True,
            "inputs": {"policy_number": "x"},
        },
    )
    with pytest.raises(wf.NotFound):
        api.call(VIEWER, "getCase", {"caseId": case["caseId"]})
    assert (
        api.call(VIEWER, "listCases", {"workflowId": "pet-reimbursement"})["items"]
        == []
    )
    listed = api.call(
        AUTHOR, "listCases", {"workflowId": "pet-reimbursement", "includeTest": True}
    )
    assert len(listed["items"]) == 1


def test_test_cases_are_listed_only_when_asked_for_by_an_author_or_admin(api):
    _draft(api)
    case = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "pet-reimbursement",
            "test": True,
            "inputs": {"policy_number": "x"},
        },
    )
    adjuster = wf.Principal("user", "sub-adj", frozenset({"Reviewer", "Viewer"}))
    asked = {"workflowId": "pet-reimbursement", "includeTest": True}
    # Not by default, for anyone: a listing shows real work.
    for who in (ADMIN, AUTHOR, VIEWER, adjuster):
        assert (
            api.call(who, "listCases", {"workflowId": "pet-reimbursement"})["items"]
            == []
        )
    # Asked for: an Admin or Author gets them, and nobody else does.
    for who in (ADMIN, AUTHOR):
        assert [c["caseId"] for c in api.call(who, "listCases", asked)["items"]] == [
            case["caseId"]
        ]
    for who in (VIEWER, adjuster):
        assert api.call(who, "listCases", asked)["items"] == []
        with pytest.raises(wf.NotFound):
            api.call(who, "getCase", {"caseId": case["caseId"]})
    assert (
        api.call(AUTHOR, "getCase", {"caseId": case["caseId"]})["caseId"]
        == (case["caseId"])
    )


def test_a_verdict_confirmer_does_not_see_test_cases(api):
    confirmer = wf.Principal(
        "service",
        "aws:111122223333:claims-role",
        roles=frozenset({"verdict-confirmer"}),
    )
    _draft(api)
    test_case = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "pet-reimbursement",
            "test": True,
            "inputs": {"policy_number": "x"},
        },
    )
    # Not found, as a case that does not exist is: neither read nor confirmed.
    with pytest.raises(wf.NotFound):
        api.call(confirmer, "getCase", {"caseId": test_case["caseId"]})
    with pytest.raises(wf.NotFound):
        api.call(confirmer, "confirmCaseVerdict", {"caseId": test_case["caseId"]})
    # A production case it still reads, whoever started it.
    _approve(api)
    production = api.call(
        STARTER,
        "startCase",
        {"workflowId": "pet-reimbursement", "inputs": {"policy_number": "x"}},
    )
    assert (
        api.call(confirmer, "getCase", {"caseId": production["caseId"]})["caseId"]
        == production["caseId"]
    )
    # A case-starter is unaffected: it reads its own case and nobody's test case.
    assert (
        api.call(STARTER, "getCase", {"caseId": production["caseId"]})["caseId"]
        == production["caseId"]
    )
    with pytest.raises(wf.NotFound):
        api.call(STARTER, "getCase", {"caseId": test_case["caseId"]})


def test_a_service_cannot_start_a_test_case(api):
    _draft(api)
    with pytest.raises(wf.Unauthorized):
        api.call(
            STARTER,
            "startCase",
            {
                "workflowId": "pet-reimbursement",
                "test": True,
                "inputs": {"policy_number": "x"},
            },
        )


def test_a_declared_operation_not_shipped_answers_unknown_operation_only_when_admitted(
    api,
):
    with pytest.raises(wf.UnknownOperation):
        api.call(ADMIN, "listTasks", {})
    with pytest.raises(wf.Unauthorized):
        api.call(VIEWER, "listTasks", {})
    with pytest.raises(wf.Unauthorized):
        api.call(ADMIN, "dropAllTables", {})


@pytest.mark.parametrize(
    ("arn", "key"),
    [
        (
            "arn:aws:sts::111122223333:assumed-role/pack-role/session-1",
            "aws:111122223333:pack-role",
        ),
        (
            "arn:aws:iam::111122223333:role/path/to/pack-role",
            "aws:111122223333:pack-role",
        ),
        ("arn:aws-us-gov:iam::111122223333:role/r", "aws-us-gov:111122223333:r"),
        ("arn:aws:iam::111122223333:user/alice", None),
        ("arn:aws:sts::111122223333:federated-user/bob", None),
        ("", None),
    ],
)
def test_only_roles_are_service_principals(arn, key):
    assert wf.role_key(arn) == key


def test_an_unregistered_role_is_refused():
    with pytest.raises(wf.Unauthorized, match="no registered"):
        wf.principal_from_iam(
            "arn:aws:iam::111122223333:role/r", lambda key: frozenset()
        )
    principal = wf.principal_from_iam(
        "arn:aws:iam::111122223333:role/r", lambda key: frozenset({"designer", "root"})
    )
    assert principal.roles == {"designer"}


def test_claims_without_a_subject_are_refused():
    with pytest.raises(wf.Unauthorized):
        wf.principal_from_claims({"cognito:groups": ["Admin"]})


def test_identifiers_the_definition_declares_are_indexed_from_inputs(api):
    _draft(api, identifiers=["policy_number"])
    case = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "pet-reimbursement",
            "test": True,
            "inputs": {"policy_number": "HPM-9"},
            "identifiers": {"claim_number": "C-9"},
        },
    )
    assert case["identifiers"] == {"policy_number": "HPM-9", "claim_number": "C-9"}
    found = api.call(
        AUTHOR,
        "searchCases",
        {"identifier": "policy_number", "value": "HPM-9", "includeTest": True},
    )
    assert [c["caseId"] for c in found["items"]] == [case["caseId"]]


# --- rule-set reads ---------------------------------------------------------------------


def _rule_set(rule_set_id="hpm-complete", form="HPM-COMPLETE-2026"):
    return {"schema": "idp-ruleset/1", "id": rule_set_id, "policyForm": form}


def test_rule_sets_are_listed_and_read_with_their_policy_form(api):
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": _rule_set()})
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": _rule_set("hpm-basic", "HPM-B")})
    _draft(api)
    listed = api.call(VIEWER, "listRuleSets", {})["items"]
    assert [(r["id"], r["policyForm"]) for r in listed] == [
        ("hpm-basic", "HPM-B"),
        ("hpm-complete", "HPM-COMPLETE-2026"),
    ]
    got = api.call(DESIGNER, "getRuleSet", {"ruleSetId": "hpm-complete"})
    assert (got["kind"], got["policyForm"], got["draftRevision"]) == (
        "ruleSet",
        "HPM-COMPLETE-2026",
        1,
    )
    assert [r["revision"] for r in got["revisions"]] == [1]
    # A workflow's metadata carries no policyForm.
    assert "policyForm" not in api.call(VIEWER, "listWorkflows", {})["items"][0]
    with pytest.raises(wf.NotFound):
        api.call(VIEWER, "getRuleSet", {"ruleSetId": "missing"})
    with pytest.raises(wf.BadRequest):
        api.call(VIEWER, "getRuleSet", {})
    with pytest.raises(wf.Unauthorized):
        api.call(REVIEWER, "listRuleSets", {})


def test_a_redrafted_rule_set_reports_its_latest_policy_form(api):
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": _rule_set(form="OLD")})
    api.call(AUTHOR, "putRuleSetDraft", {"ruleSet": _rule_set(form="NEW")})
    assert api.call(AUTHOR, "getRuleSet", {"ruleSetId": "hpm-complete"})[
        "policyForm"
    ] == ("NEW")


# --- listCases across workflows --------------------------------------------------------


def test_list_cases_by_status_reads_the_status_from_the_cases_not_the_index(
    api, monkeypatch
):
    """The case indexes project keys only, and DynamoDB refuses a filter on an attribute
    an index doesn't project (a ValidationException; moto doesn't check it)."""
    _draft(api)
    _approve(api)
    started = [
        api.call(
            AUTHOR,
            "startCase",
            {"workflowId": "pet-reimbursement", "inputs": {"policy_number": n}},
        )["caseId"]
        for n in ("x", "y")
    ]
    api.cases.table.update_item(
        Key={"PK": f"CASE#{started[0]}", "SK": "META"},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": "closed"},
    )
    sent = []
    query = api.cases.table.query
    monkeypatch.setattr(
        api.cases.table, "query", lambda **kw: sent.append(kw) or query(**kw)
    )
    closed = api.call(
        AUTHOR, "listCases", {"workflowId": "pet-reimbursement", "status": "closed"}
    )["items"]
    assert [c["caseId"] for c in closed] == [started[0]]
    assert sent and all("FilterExpression" not in kw for kw in sent)


def test_list_cases_without_a_workflow_lists_every_readable_case_newest_first(api):
    _draft(api)
    _approve(api)
    _draft(api, id="other-flow", name="Other")
    live = api.call(
        AUTHOR,
        "startCase",
        {"workflowId": "pet-reimbursement", "inputs": {"policy_number": "x"}},
    )["caseId"]
    test_case = api.call(
        AUTHOR,
        "startCase",
        {"workflowId": "other-flow", "test": True, "inputs": {"policy_number": "x"}},
    )["caseId"]
    latest = api.call(
        AUTHOR,
        "startCase",
        {"workflowId": "pet-reimbursement", "inputs": {"policy_number": "y"}},
    )["caseId"]
    everything = api.call(AUTHOR, "listCases", {"includeTest": True})["items"]
    assert [c["caseId"] for c in everything] == [latest, test_case, live]
    # A Viewer does not see the test case.
    assert [c["caseId"] for c in api.call(VIEWER, "listCases", {})["items"]] == [
        latest,
        live,
    ]
    # Paged, and the token is bound to the caller.
    page = api.call(AUTHOR, "listCases", {"limit": 2, "includeTest": True})
    assert len(page["items"]) == 2 and page["nextToken"]
    rest = api.call(
        AUTHOR, "listCases", {"nextToken": page["nextToken"], "includeTest": True}
    )
    assert [c["caseId"] for c in page["items"] + rest["items"]] == [
        latest,
        test_case,
        live,
    ]
    with pytest.raises(wf.BadRequest, match="another caller"):
        api.call(ADMIN, "listCases", {"nextToken": page["nextToken"]})
    # A service with no case-listing role is still refused.
    with pytest.raises(wf.Unauthorized):
        api.call(STARTER, "listCases", {})
