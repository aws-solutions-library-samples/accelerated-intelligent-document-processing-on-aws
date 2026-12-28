# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""wait_document: registering a waiter, correlating a document that arrives on its own,
the sweeper, and the compiled wait.

The registrar and the correlator run against moto (the case table, and a tracking table
read through the host's own document service, whose ``DocumentAttributes`` carry the
attributes the host decoded at intake). The replay test runs a compiled definition in
``asl_sim.Machine``, whose wait_document task invokes the real step runner and then
plays the host: it writes an ordinary upload's tracking row and section result, and
hands its manifest's Object Created event to the real signal.
"""

import json
import logging

import boto3
import pytest
from moto import mock_aws

from idp_common.dynamodb.service import DocumentDynamoDBService
from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.compiler import (
    DOCUMENT_TIMED_OUT,
    compile,
    structural_problems,
)
from idp_common.workflows.correlation import (
    AMBIGUOUS_METRIC,
    WAITFACTS_PK,
    DocumentCorrelator,
    WaitRegistrar,
    arrival_key_of,
    fact_key,
    waiter_key,
)
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.documents import DocumentSignal, TaskTokens, s3_json_reader
from idp_common.workflows.documents import token_key as doc_token_key
from idp_common.workflows.models import (
    WorkflowDefinition,
    parse_definition,
    unshipped_steps,
    validate_definition,
)
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.runtime import StateMachines
from idp_common.workflows.steps import StepRunner, _comparable

from .asl_sim import Machine
from .test_documents import OUTPUT, FakeStepFunctions, Host
from .workflow_fixtures import (
    ARN_PREFIX,
    GoldenEngine,
    StubStepFunctions,
    emitted,
    make_table,
    recorded_metrics,
)

pytestmark = pytest.mark.unit

ARN = "arn:aws-test:lambda:us-east-1:111122223333:function:idp-workflow-steps"
TOKEN = "AQB-secret-wait-token"
ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))
CLAIM = "CLM-SECRET-77"
STEP = {
    "id": "vet",
    "type": "wait_document",
    "title": "Vet notes",
    "correlateBy": "claim_number",
    "timeoutSeconds": 900,
}
# An extraction result carrying the claim number as an extracted field.
NOTES = json.dumps(
    {
        "inference_result": {"claim_number": CLAIM, "diagnosis": "otitis"},
        "explainability_info": [{"claim_number": {"confidence": 0.97}}],
    }
)


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_REGION", raising=False)
    with mock_aws():
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=OUTPUT)
        resource = boto3.resource("dynamodb")
        cases = CaseStore(make_table(resource, "cases", gsi=True))
        tracking = make_table(resource, "tracking")
        sfn = FakeStepFunctions()
        metrics, metric_lines = recorded_metrics()
        service = DocumentDynamoDBService(table_name="tracking")

        def tracked(key):
            return service.get_document(key, consistent_read=True)

        correlator = DocumentCorrelator(
            cases=cases,
            tokens=TaskTokens(sfn),
            tracking=tracked,
            read_json=s3_json_reader(s3),
            output_bucket=OUTPUT,
            metrics=metrics,
        )
        signal = DocumentSignal(
            cases=cases,
            tokens=TaskTokens(sfn),
            tracking=tracked,
            read_json=s3_json_reader(s3),
            output_bucket=OUTPUT,
            waits=correlator,
            metrics=metrics,
        )
        yield {
            "s3": s3,
            "cases": cases,
            "sfn": sfn,
            "registrar": WaitRegistrar(cases=cases, tokens=TaskTokens(sfn)),
            "signal": signal,
            "correlator": correlator,
            "host": Host(s3, tracking),
            "tracking": tracking,
            "resource": resource,
            "metrics": metric_lines,
        }


def _case(cases, claim=CLAIM):
    case, _ = cases.start_case(
        workflow={"id": "wf", "revision": 1},
        rule_set=None,
        inputs={},
        identifiers={"claim_number": claim} if claim else {},
        started_by={"kind": "user", "id": "u"},
    )
    return case


def _register(world, case, token=TOKEN, entered="t1", **step):
    return world["registrar"].register(
        case,
        "vet",
        {**STEP, **step},
        {"taskToken": token, "enteredTime": entered},
    )


def _arrive(
    world, key, *, attributes=None, sections=None, status="COMPLETED", profile=None
):
    """An ordinary upload the host processed, with the attributes it decoded and the
    profile its intake resolved (``ConfigVersion``)."""
    world["host"].process(
        key, status=status, sections=sections or [("VetNotes", NOTES)]
    )
    row = {"PK": f"doc#{key}", "SK": "none"}
    if attributes:
        world["tracking"].update_item(
            Key=row,
            UpdateExpression="SET DocumentAttributes = :a",
            ExpressionAttributeValues={":a": attributes},
        )
    if profile:
        world["tracking"].update_item(
            Key=row,
            UpdateExpression="SET ConfigVersion = :p",
            ExpressionAttributeValues={":p": profile},
        )
    return world["signal"].on_object(OUTPUT, f"{key}/runs/r-1/manifest.json")


# --- keys ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("inbox/vet.pdf/runs/r-1/manifest.json", ("inbox/vet.pdf", "manifest")),
        ("vet.pdf/review/status.json", ("vet.pdf", "review")),
        ("a/b/c/vet.pdf/runs/r/manifest.json", ("a/b/c/vet.pdf", "manifest")),
        ("workflows/c-1/read/a.pdf/runs/r/manifest.json", (None, "")),
        ("inbox/vet.pdf/sections/1/result.json", (None, "")),
    ],
)
def test_an_arrival_key_maps_back_to_its_document(key, expected):
    assert arrival_key_of(key) == expected


def test_the_host_decodes_the_attribute_a_wait_correlates_by():
    from idp_common.document_attributes import encode_for_upload, metadata_name_to_key

    metadata, sidecar = encode_for_upload({"claim_number": CLAIM})
    assert sidecar is None and metadata == {"idp-attr-claim-number": CLAIM}
    assert metadata_name_to_key("idp-attr-claim-number") == "claim_number"


# --- registration ------------------------------------------------------------------------


def test_a_wait_registers_a_waiter_and_sets_the_case_waiting(aws):
    case = _case(aws["cases"])
    assert _register(aws, case, matchFact="claim_ref", documentClass="VetNotes") == {
        "status": "waiting",
        "output": {},
    }
    table = aws["cases"].table
    waiter = table.get_item(
        Key=waiter_key("claim_number", CLAIM, case["caseId"], "vet")
    )["Item"]
    assert waiter["token"] == TOKEN and waiter["documentClass"] == "VetNotes"
    assert waiter["matchFact"] == "claim_ref"
    token = table.get_item(Key=doc_token_key(case["caseId"], "vet"))["Item"]
    assert token["kind"] == "wait_document" and token["waitPk"] == waiter["PK"]
    assert table.get_item(Key=fact_key("claim_number", "claim_ref"))["Item"]
    summary = aws["cases"].get_case(case["caseId"])
    assert summary["status"] == "waiting"
    on = summary["waitingOn"]
    assert on["kind"] == "document" and on["stepId"] == "vet"
    assert on["waitingFor"] == "claim_number"
    assert set(on) >= {"documentClass", "title"}
    assert on["expiresAt"] == waiter["expiresAt"] and on["since"] == waiter["since"]
    started = aws["cases"].events(case["caseId"])[-1]
    assert started["type"] == "wait_started"
    assert started["output"]["waitingFor"] == "claim_number"
    assert CLAIM not in json.dumps(started)
    assert aws["sfn"].sent == {}


def test_a_retried_invoke_renews_the_token_only(aws):
    case = _case(aws["cases"])
    _register(aws, case)
    _register(aws, case, token="tok-2")
    table = aws["cases"].table
    waiter = table.get_item(
        Key=waiter_key("claim_number", CLAIM, case["caseId"], "vet")
    )["Item"]
    assert waiter["token"] == "tok-2"
    assert [e["type"] for e in aws["cases"].events(case["caseId"])].count(
        "wait_started"
    ) == 1


def test_a_case_without_the_identifier_refers_at_once(aws):
    case = _case(aws["cases"], claim=None)
    result = _register(aws, case)
    assert result["status"] == "refer"
    assert "no claim_number identifier" in result["reason"]
    assert aws["sfn"].sent[TOKEN]["ok"]["status"] == "refer"
    error = aws["cases"].events(case["caseId"])[-1]
    assert error["type"] == "error" and error["output"]["code"] == "WaitRefused"


def test_an_invoke_without_a_token_raises_for_the_catch(aws):
    with pytest.raises(ValueError, match="task token"):
        aws["registrar"].register(_case(aws["cases"]), "vet", STEP, {})


def test_a_wait_records_the_profile_it_reads_where_a_sender_can_see_it(aws):
    case = _case(aws["cases"])
    _register(aws, case, profile="vet-notes")
    waiter = aws["cases"].table.get_item(
        Key=waiter_key("claim_number", CLAIM, case["caseId"], "vet")
    )["Item"]
    assert waiter["profile"] == "vet-notes"
    on = aws["cases"].get_case(case["caseId"])["waitingOn"]
    assert on["profile"] == "vet-notes"
    started = aws["cases"].events(case["caseId"])[-1]
    assert started["type"] == "wait_started"
    assert started["output"]["profile"] == "vet-notes"


def test_a_wait_naming_a_profile_the_stack_lacks_refers_at_once(aws):
    registrar = WaitRegistrar(
        cases=aws["cases"],
        tokens=TaskTokens(aws["sfn"]),
        profile_exists=lambda name: name == "vet-notes",
    )
    case = _case(aws["cases"])
    result = registrar.register(
        case,
        "vet",
        {**STEP, "profile": "vet-note"},
        {"taskToken": TOKEN, "enteredTime": "t1"},
    )
    assert result["status"] == "refer"
    assert result["reason"] == (
        "vet names profile 'vet-note', which is not a configuration profile of this "
        "stack"
    )
    assert aws["sfn"].sent[TOKEN]["ok"]["status"] == "refer"
    error = aws["cases"].events(case["caseId"])[-1]
    assert error["type"] == "error" and error["output"]["code"] == "WaitRefused"
    items = aws["cases"].table.scan()["Items"]
    assert not [i for i in items if str(i["PK"]).startswith("WAIT")]
    # A profile the stack has registers, and so does a step that names none.
    for token, step in (("tok-2", {"profile": "vet-notes"}), ("tok-3", {})):
        other = _case(aws["cases"], claim=f"CLM-{token}")
        args = {"taskToken": token, "enteredTime": "t1"}
        assert registrar.register(other, "vet", {**STEP, **step}, args) == {
            "status": "waiting",
            "output": {},
        }


def test_correlate_by_must_be_an_identifier_name():
    definition = _definition()
    definition["steps"][0]["correlateBy"] = "Claim-Number"
    problems = validate_definition(WorkflowDefinition.model_validate(definition))
    assert any("not an identifier name" in p for p in problems)


# --- correlation ------------------------------------------------------------------------


def test_a_document_carrying_the_identifier_resolves_the_wait(aws, caplog):
    caplog.set_level(logging.DEBUG, logger="idp_common.workflows")
    case = _case(aws["cases"])
    _register(aws, case)
    outcome = _arrive(
        aws, "inbox/vet notes.pdf", attributes={"claim_number": CLAIM, "x": "y"}
    )
    assert outcome == "resolved"
    sent = aws["sfn"].sent[TOKEN]["ok"]
    assert sent["status"] == "ok"
    assert sent["output"] == {
        "status": "COMPLETED",
        "class": "VetNotes",
        "facts": {"claim_number": CLAIM, "diagnosis": "otitis"},
        "sections": [
            {
                "class": "VetNotes",
                "pages": [1],
                "facts": {"claim_number": CLAIM, "diagnosis": "otitis"},
            }
        ],
        "documentKey": "inbox/vet notes.pdf",
    }
    events = aws["cases"].events(case["caseId"])
    resolved, result = events[-2], events[-1]
    assert resolved["type"] == "wait_resolved"
    assert resolved["output"]["method"] == "identifier"
    assert resolved["output"]["documentKey"] == "inbox/vet notes.pdf"
    assert "identifier attribute" in resolved["summary"]
    assert result["type"] == "document_result" and result["stepId"] == "vet"
    context = fold(events)
    assert context["facts"]["vet"]["diagnosis"] == "otitis"
    assert context["documents"] == [
        {
            "stepId": "vet",
            "key": "inbox/vet notes.pdf",
            "class": "VetNotes",
            "label": "Vet notes",
            "status": "COMPLETED",
        }
    ]
    table = aws["cases"].table
    assert "Item" not in table.get_item(
        Key=waiter_key("claim_number", CLAIM, case["caseId"], "vet")
    )
    assert "Item" not in table.get_item(Key=doc_token_key(case["caseId"], "vet"))
    summary = aws["cases"].get_case(case["caseId"])
    assert summary["status"] == "running" and summary["waitingOn"] is None
    # The same document announced again finds nothing waiting.
    assert (
        aws["signal"].on_object(OUTPUT, "inbox/vet notes.pdf/runs/r-2/manifest.json")
        == "unmatched"
    )
    for secret in (TOKEN, CLAIM, "otitis", "inbox/vet"):
        assert secret not in caplog.text


def test_a_correlated_documents_result_keeps_each_sections_facts(aws):
    """A wait_document step's result has the run_profile shape, sections included."""
    case = _case(aws["cases"])
    _register(aws, case)
    later = json.dumps(
        {"inference_result": {"claim_number": CLAIM, "diagnosis": "healed"}}
    )
    outcome = _arrive(
        aws,
        "inbox/a.pdf",
        attributes={"claim_number": CLAIM},
        sections=[("VetNotes", NOTES), ("VetNotes", later)],
    )
    assert outcome == "resolved"
    output = aws["sfn"].sent[TOKEN]["ok"]["output"]
    assert output["facts"] == {"claim_number": CLAIM, "diagnosis": "otitis"}
    assert output["sections"] == [
        {
            "class": "VetNotes",
            "pages": [1],
            "facts": {"claim_number": CLAIM, "diagnosis": "otitis"},
        },
        {
            "class": "VetNotes",
            "pages": [2],
            "facts": {"claim_number": CLAIM, "diagnosis": "healed"},
        },
    ]


def test_a_correlated_document_too_large_for_a_result_records_no_values(
    aws, monkeypatch
):
    monkeypatch.setattr("idp_common.workflows.correlation.MAX_OUTPUT_BYTES", 10)
    case = _case(aws["cases"])
    _register(aws, case)
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}) == (
        "referred"
    )
    (result,) = [
        e["output"]
        for e in aws["cases"].events(case["caseId"])
        if e["type"] == "document_result"
    ]
    assert result["facts"] == {}
    assert [s["facts"] for s in result["sections"]] == [{}]
    assert result["sections"][0]["fields"] == ["claim_number", "diagnosis"]


def test_a_document_of_another_class_does_not_resolve_it(aws):
    case = _case(aws["cases"])
    _register(aws, case, documentClass="Invoice")
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}) == (
        "unmatched"
    )
    assert aws["sfn"].sent == {}
    _register(aws, case, entered="t2", documentClass="vetnotes")
    assert _arrive(aws, "inbox/b.pdf", attributes={"claim_number": CLAIM}) == (
        "resolved"
    )


def test_a_document_uploaded_under_another_profile_leaves_the_wait_going(aws, caplog):
    caplog.set_level(logging.DEBUG, logger="idp_common.workflows")
    case = _case(aws["cases"])
    _register(aws, case, profile="vet-notes")
    claim = {"claim_number": CLAIM}
    # Sent without the step's profile, so processed under the stack's active one.
    assert _arrive(aws, "inbox/a.pdf", attributes=claim, profile="default") == (
        "other-profile"
    )
    assert aws["sfn"].sent == {}
    assert aws["cases"].get_case(case["caseId"])["status"] == "waiting"
    types = [e["type"] for e in aws["cases"].events(case["caseId"])]
    assert "wait_resolved" not in types and "document_result" not in types
    assert "1 waiting step(s) match this document" in caplog.text
    assert "another profile" in caplog.text
    for secret in (TOKEN, CLAIM, "inbox/a"):
        assert secret not in caplog.text
    # Reprocessed under the step's profile, the same document resolves the wait.
    assert _arrive(aws, "inbox/a.pdf", attributes=claim, profile="vet-notes") == (
        "resolved"
    )
    output = aws["sfn"].sent[TOKEN]["ok"]["output"]
    assert output["documentKey"] == "inbox/a.pdf"
    assert output["facts"]["diagnosis"] == "otitis"


def test_a_document_with_no_recorded_profile_does_not_resolve_a_wait_naming_one(aws):
    case = _case(aws["cases"])
    _register(aws, case, profile="vet-notes")
    # No attribute: the extracted claim number finds the waiter, which reads another
    # profile's documents.
    assert _arrive(aws, "inbox/scan.pdf") == "other-profile"
    assert aws["sfn"].sent == {}


def test_a_wait_naming_no_profile_takes_a_document_under_any_profile(aws):
    case = _case(aws["cases"])
    _register(aws, case)
    assert (
        _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}, profile="any")
        == "resolved"
    )


def test_the_profile_tells_two_waiting_steps_apart(aws):
    notes, bills = _case(aws["cases"]), _case(aws["cases"])
    _register(aws, notes, token="tok-notes", profile="vet-notes")
    _register(aws, bills, token="tok-bills", profile="vet-bills")
    outcome = _arrive(
        aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}, profile="vet-bills"
    )
    assert outcome == "resolved"
    assert list(aws["sfn"].sent) == ["tok-bills"]
    assert emitted(aws["metrics"]) == []


def test_the_profile_is_compared_before_the_class(aws):
    """The class is what the document's own profile read, so a document under another
    profile is reported as such, whatever class that profile gave it."""
    case = _case(aws["cases"])
    _register(aws, case, profile="vet-notes", documentClass="VetNotes")
    outcome = _arrive(
        aws,
        "inbox/a.pdf",
        attributes={"claim_number": CLAIM},
        sections=[("Other", NOTES)],
        profile="default",
    )
    assert outcome == "other-profile"


def test_an_extracted_identifier_resolves_it_when_no_attribute_does(aws):
    case = _case(aws["cases"])
    _register(aws, case)
    assert _arrive(aws, "inbox/scan.pdf") == "resolved"
    resolved = [
        e for e in aws["cases"].events(case["caseId"]) if e["type"] == "wait_resolved"
    ]
    assert resolved[0]["output"]["method"] == "extracted"


def test_the_extracted_field_is_the_step_match_fact(aws):
    case = _case(aws["cases"])
    _register(aws, case, matchFact="claim_ref")
    # The document extracts claim_number, which is not the field this step reads.
    assert _arrive(aws, "inbox/scan.pdf") == "unmatched"
    notes = json.dumps({"inference_result": {"claim_ref": CLAIM}})
    assert _arrive(aws, "inbox/ref.pdf", sections=[("VetNotes", notes)]) == "resolved"


def test_an_attribute_naming_another_value_is_not_overruled_by_extraction(aws):
    case = _case(aws["cases"])
    _register(aws, case)
    # The extracted claim number matches, but the document says it is another claim.
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": "CLM-OTHER"}) == (
        "unmatched"
    )
    assert aws["sfn"].sent == {}


def test_two_waiting_steps_attach_to_none_and_count_the_ambiguity(aws, caplog):
    caplog.set_level(logging.DEBUG, logger="idp_common.workflows")
    first, second = _case(aws["cases"]), _case(aws["cases"])
    _register(aws, first, token="tok-a")
    _register(aws, second, token="tok-b")
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}) == (
        "ambiguous"
    )
    assert aws["sfn"].sent == {}
    assert emitted(aws["metrics"]) == [(AMBIGUOUS_METRIC, {}, 1)]
    assert aws["metrics"][0]["StackName"] == "idp-test"
    for case in (first, second):
        types = [e["type"] for e in aws["cases"].events(case["caseId"])]
        assert "wait_resolved" not in types and "document_result" not in types
    assert "2 waiting steps" in caplog.text
    assert CLAIM not in caplog.text and "inbox/a" not in caplog.text


def test_a_document_nobody_waits_for_is_ignored(aws, caplog):
    caplog.set_level(logging.INFO, logger="idp_common.workflows")
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}) == (
        "unmatched"
    )
    assert "no step waits" in caplog.text and CLAIM not in caplog.text


@pytest.mark.parametrize("status", ["FAILED", "HITL_IN_PROGRESS", "EXTRACTING"])
def test_a_document_that_did_not_complete_resolves_nothing(aws, status):
    case = _case(aws["cases"])
    _register(aws, case)
    assert (
        _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}, status=status)
        == "not-final"
    )
    assert aws["sfn"].sent == {}
    assert aws["cases"].get_case(case["caseId"])["status"] == "waiting"


def test_a_claimed_waiter_is_resolved_once(aws):
    case = _case(aws["cases"])
    _register(aws, case)
    aws["cases"].table.update_item(
        Key=waiter_key("claim_number", CLAIM, case["caseId"], "vet"),
        UpdateExpression="SET claimedAt = :n",
        ExpressionAttributeValues={":n": int(aws["correlator"].clock())},
    )
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}) == (
        "already-resolved"
    )
    assert aws["sfn"].sent == {}


def test_a_workflow_submission_is_left_to_the_run_profile_signal(aws):
    case = _case(aws["cases"])
    _register(aws, case)
    key = f"workflows/{case['caseId']}/read/a.pdf"
    outcome = _arrive(aws, key, attributes={"claim_number": CLAIM})
    assert outcome == "not-waiting"
    assert aws["sfn"].sent == {}


def test_a_wait_cancelled_by_its_timeout_is_not_resolved_later(aws):
    case = _case(aws["cases"])
    _register(aws, case)
    assert aws["registrar"].cancel(case["caseId"], "vet") is True
    assert aws["cases"].get_case(case["caseId"])["status"] == "running"
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}) == (
        "unmatched"
    )
    assert aws["registrar"].cancel(case["caseId"], "vet") is False


# --- the sweeper -------------------------------------------------------------------------


def test_the_sweeper_fails_expired_waiters_and_removes_stale_ones(aws):
    cases = aws["cases"]
    late, ended, live = _case(cases), _case(cases, "CLM-2"), _case(cases, "CLM-3")
    _register(aws, late, token="tok-late")
    _register(aws, ended, token="tok-ended")
    _register(aws, live, token="tok-live")
    table = cases.table
    table.update_item(
        Key=waiter_key("claim_number", CLAIM, late["caseId"], "vet"),
        UpdateExpression="SET expiresAt = :e",
        ExpressionAttributeValues={":e": 1},
    )
    cases.set_status(ended["caseId"], "closed")
    table.put_item(
        Item={**fact_key("claim_number", "old"), "matchFact": "old", "expiresAt": 1}
    )
    counts = aws["signal"].sweep()
    assert counts["timed-out"] == 1 and counts["stale"] == 1
    assert counts["waiting"] == 1 and counts["registration-expired"] == 1
    assert aws["sfn"].sent["tok-late"]["error"] == DOCUMENT_TIMED_OUT
    assert "tok-ended" not in aws["sfn"].sent
    remaining = {i["PK"] for i in table.scan()["Items"] if i["PK"].startswith("WAIT")}
    assert remaining == {"WAIT#claim_number#CLM-3", WAITFACTS_PK}
    assert cases.get_case(late["caseId"])["status"] == "running"


# --- compilation --------------------------------------------------------------------------


def _definition(fork=False):
    wait = {
        **STEP,
        "export": {"as": "{% $merge([$context, {'vet': $output.facts}]) %}"},
    }
    steps = [
        wait,
        {
            "id": "decide",
            "type": "switch",
            "cases": [
                {
                    "name": "known",
                    "when": "{% $context.vet.diagnosis = 'otitis' %}",
                    "then": "approve",
                }
            ],
            "default": "decline",
        },
        {"id": "approve", "type": "verdict", "verdict": "approve"},
        {"id": "decline", "type": "verdict", "verdict": "decline"},
    ]
    if fork:
        policy = {
            **wait,
            "id": "pol",
            "title": "Policy letter",
            "correlateBy": "policy_number",
            "export": {"as": "{% $merge([$context, {'pol': $output.facts}]) %}"},
        }
        steps[0] = {
            "id": "gather",
            "type": "fork",
            "branches": [
                {"name": "vet", "steps": [wait]},
                {"name": "pol", "steps": [policy]},
            ],
        }
    return {
        "schema": "idp-workflow/1",
        "id": "doc",
        "identifiers": ["claim_number"],
        "steps": steps,
    }


def test_wait_document_runs_in_this_release_and_collect_set_does_not():
    assert unshipped_steps(parse_definition(_definition())) == {}
    definition = _definition()
    definition["steps"].insert(
        0,
        {
            "id": "set",
            "type": "collect_set",
            "correlateBy": "claim_number",
            "model": "ruleset:x",
            "decision": "complete",
        },
    )
    assert list(unshipped_steps(parse_definition(definition))) == ["set"]


def test_wait_document_compiles_to_a_task_that_waits_for_its_token():
    asl = compile(
        parse_definition(_definition()),
        step_function_arn=ARN,
        state_machine_name="idp-wf-doc-r1",
    )
    assert structural_problems(asl) == []
    states = asl["States"]
    task = states["vet"]
    assert task["Resource"] == "arn:aws-test:states:::lambda:invoke.waitForTaskToken"
    assert task["TimeoutSeconds"] == 900
    payload = task["Arguments"]["Payload"]
    assert payload["kind"] == "wait_document" and payload["stepId"] == "vet"
    assert payload["args"]["taskToken"] == "{% $states.context.Task.Token %}"
    assert payload["step"]["correlateBy"] == "claim_number"
    assert payload["previousStepId"] == "{% $last_step %}"
    assert [c["ErrorEquals"] for c in task["Catch"]] == [
        ["States.Timeout", DOCUMENT_TIMED_OUT],
        ["States.ALL"],
    ]
    assert [c["Next"] for c in task["Catch"]] == ["vet.timeout", "vet.error"]
    assert states["vet.timeout"]["Next"] == "Refer"
    assert "did not arrive in time" in states["vet.timeout"]["Comment"]
    assert [c["Next"] for c in states["vet.route"]["Choices"]] == ["decide"]
    assert "'facts': $merge([$context.facts, {'vet'" in task["Assign"]["context"]
    assert task["Assign"]["last_step"] == "vet"


def test_a_wait_timeout_goes_to_on_timeout_when_the_step_names_one():
    definition = _definition()
    definition["steps"][0]["onTimeout"] = "decline"
    states = compile(
        parse_definition(definition), step_function_arn=ARN, state_machine_name="x"
    )["States"]
    assert states["vet.timeout"]["Next"] == "decline"


# --- replay ------------------------------------------------------------------------------


@pytest.fixture
def world(aws):
    resource = aws["resource"]
    definitions = DefinitionStore(make_table(resource, "workflows"))
    policies = PolicyStore(make_table(resource, "policies"))
    sfn = StubStepFunctions()
    api = wf.Api(
        cases=aws["cases"],
        definitions=definitions,
        policies=policies,
        state_machines=StateMachines(
            client=sfn,
            stack_name="idp",
            arn_prefix=ARN_PREFIX,
            role_arn="arn:aws-test:iam::111122223333:role/wf",
            step_function_arn=ARN,
        ),
    )
    runner = StepRunner(
        aws["cases"],
        definitions,
        policies,
        GoldenEngine().engine(),
        waits=aws["registrar"],
    )
    return {**aws, "api": api, "sfn_stub": sfn, "runner": runner}


def _run_case(world, definition, arrive):
    api = world["api"]
    api.call(AUTHOR, "putWorkflowDraft", {"definition": definition})
    approved = api.call(ADMIN, "approveRevision", {"workflowId": "doc", "revision": 1})
    assert approved["status"] == "approved"
    started = api.call(
        AUTHOR,
        "startCase",
        {
            "workflowId": "doc",
            "inputs": {},
            "identifiers": {"claim_number": CLAIM, "policy_number": "POL-9"},
        },
    )
    execution = world["sfn_stub"].executions[-1]
    asl = json.loads(
        world["sfn_stub"].machines[execution["stateMachineArn"]]["definition"]
    )
    checks = []

    def run_and_check(arguments):
        case_id = arguments["caseId"]
        before = len(api.cases.events(case_id))
        result = world["runner"].run(arguments)
        events = api.cases.events(case_id)
        new = events[before:]
        own = next(
            (e for e in new if e["type"] != "context_exported"),
            new[-1] if new else None,
        )
        replayed = fold(events, at_seq=own["seq"] - 1 if own else events[-1]["seq"])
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

    def invoke(resource, arguments):
        if not resource.endswith(":lambda:invoke.waitForTaskToken"):
            return run_and_check(arguments)
        payload = arguments["Payload"]
        run_and_check(payload)
        token = payload["args"]["taskToken"]
        if token not in world["sfn"].sent:
            arrive(payload["stepId"])
        sent = world["sfn"].sent[token]
        if "error" in sent:
            raise type(sent["error"], (Exception,), {})(sent["cause"])
        return sent["ok"]

    machine = Machine(asl, invoke)
    output = machine.run(json.loads(execution["input"]))
    return started, output, machine, checks


def test_an_awaited_documents_facts_decide_the_case_and_replay_matches(world):
    started, output, machine, checks = _run_case(
        world,
        _definition(),
        lambda step: _arrive(
            world, "inbox/vet.pdf", attributes={"claim_number": CLAIM}
        ),
    )
    assert checks == ["wait_document:vet", "verdict:approve"]
    assert output["output"]["verdict"] == "approve"
    state = world["api"].call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})
    assert state["context"]["vet"]["diagnosis"] == "otitis"
    assert [d["key"] for d in state["context"]["documents"]] == ["inbox/vet.pdf"]
    exported = [e for e in state["events"] if e["type"] == "context_exported"]
    # The export of vet is recorded by the verdict, under the id of the step that
    # made it, and holds only the export: the facts and the document entry the step's
    # result wrote are already the fold of document_result.
    assert [
        (e["stepId"], e["output"]["recordedBy"], sorted(e["output"]["values"]))
        for e in exported
    ] == [("vet", "approve", ["vet"])]
    assert world["api"].cases.get_case(started["caseId"])["status"] == "closed"


def test_awaited_documents_in_fork_branches_join_and_replay_matches(world):
    def arrive(step):
        if step == "vet":
            _arrive(world, "inbox/vet.pdf", attributes={"claim_number": CLAIM})
        else:
            _arrive(world, "mail/policy.pdf", attributes={"policy_number": "POL-9"})

    started, output, machine, checks = _run_case(world, _definition(fork=True), arrive)
    assert checks == ["wait_document:vet", "wait_document:pol", "verdict:approve"]
    assert output["output"]["verdict"] == "approve"
    context = world["api"].call(AUTHOR, "getCaseState", {"caseId": started["caseId"]})[
        "context"
    ]
    assert sorted(context["facts"]) == ["pol", "vet"]
    assert [d["stepId"] for d in context["documents"]] == ["vet", "pol"]


def test_a_compiled_wait_takes_only_its_profiles_reading_and_replay_matches(world):
    definition = _definition()
    definition["steps"][0]["profile"] = "vet-notes"
    outcomes = []

    def arrive(step):
        claim = {"claim_number": CLAIM}
        # Uploaded without the step's profile, then reprocessed under it.
        for profile in ("default", "vet-notes"):
            outcomes.append(
                _arrive(world, "inbox/vet.pdf", attributes=claim, profile=profile)
            )

    started, output, machine, checks = _run_case(world, definition, arrive)
    assert outcomes == ["other-profile", "resolved"]
    assert checks == ["wait_document:vet", "verdict:approve"]
    assert output["output"]["verdict"] == "approve"


def test_a_wait_that_times_out_refers_and_cancels_its_waiter(world):
    def arrive_late(step):
        token = next(
            i["token"]
            for i in world["cases"].table.scan()["Items"]
            if i["PK"].startswith("WAIT#")
        )
        world["sfn"].sent[token] = {"error": "States.Timeout", "cause": ""}

    started, output, machine, _ = _run_case(world, _definition(), arrive_late)
    assert "vet.timeout" in machine.visited
    assert output["output"]["verdict"] == "refer"
    items = world["cases"].table.scan()["Items"]
    assert not [i for i in items if i["PK"].startswith("WAIT#")]
    events = world["api"].cases.events(started["caseId"])
    assert any(
        e["type"] == "error" and e["output"]["code"] == "States.Timeout" for e in events
    )


# --- metrics ---------------------------------------------------------------------------


@pytest.mark.parametrize("default", [True, False])
def test_facts_too_large_for_a_result_count_a_default_refer_only_when_unrouted(
    aws, monkeypatch, default
):
    """The step function judges at registration whether the step routes a refer
    (``referDefault`` on the waiter); the correlator counts DefaultRefer by it when the
    document's facts refer the step."""
    monkeypatch.setattr("idp_common.workflows.correlation.MAX_OUTPUT_BYTES", 10)
    case = _case(aws["cases"])
    _register(aws, case, referDefault=default)
    (waiter,) = [
        item
        for item in aws["cases"].table.scan()["Items"]
        if str(item["PK"]).startswith("WAIT#")
    ]
    assert waiter["referDefault"] is default
    assert _arrive(aws, "inbox/a.pdf", attributes={"claim_number": CLAIM}) == "referred"
    refused = (
        "StepErrors",
        {"WorkflowId": "wf", "StepKind": "wait_document", "ErrorCode": "StepRefused"},
        1,
    )
    expected = [refused] + (
        [("DefaultRefer", {"WorkflowId": "wf"}, 1)] if default else []
    )
    assert emitted(aws["metrics"]) == expected
    assert CLAIM not in json.dumps(aws["metrics"])
    # The refusal is in the case history, with its reason and no value.
    error = aws["cases"].events(case["caseId"])[-1]
    assert error["type"] == "error" and error["output"]["code"] == "StepRefused"
    assert error["output"]["stepType"] == "wait_document"
    assert error["output"]["message"].startswith("the facts of")
