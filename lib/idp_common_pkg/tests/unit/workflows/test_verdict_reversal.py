# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""confirmCaseVerdict and reverseCaseVerdict (D-20, amended).

A case's deltas are final when its accumulate step applies them. ``reverseCaseVerdict``
is the one way to take them back off: an Admin's, recorded once with the reason.
``confirmCaseVerdict`` records that the system of record accepted the verdict and changes
no total. Each case here is run step by step through the real step runner, on the same
moto tables the API reads, so the entries reversed are the ones the runtime wrote.
"""

import boto3
import pytest
from moto import mock_aws

from idp_common.workflows import api as wf
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.definitions import DefinitionStore
from idp_common.workflows.policies import PolicyStore
from idp_common.workflows.steps import StepRunner

from .workflow_fixtures import (
    CLAIM_INPUTS,
    GoldenEngine,
    claim_definition,
    make_table,
    policy,
    rule_set,
)

pytestmark = pytest.mark.unit

WHO = {"kind": "user", "id": "sub-admin"}
ADMIN = wf.Principal("user", "sub-admin", frozenset({"Admin"}))
AUTHOR = wf.Principal("user", "sub-author", frozenset({"Author"}))
VIEWER = wf.Principal("user", "sub-viewer", frozenset({"Viewer"}))
CONFIRMER = wf.Principal(
    "service", "aws:1:claims", roles=frozenset({"verdict-confirmer"})
)
STARTER = wf.Principal("service", "aws:1:starter", roles=frozenset({"case-starter"}))
ON = "2026-03-04"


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
        runner = StepRunner(cases, definitions, policies, GoldenEngine().engine())
        api = wf.Api(cases=cases, definitions=definitions, policies=policies)
        yield runner, api


def _run(runner, case_id, kind, step, args, step_id, **extra):
    return runner.run(
        {
            "caseId": case_id,
            "stepId": step_id,
            "kind": kind,
            "step": step,
            "args": args,
            "context": fold(runner.cases.events(case_id)),
            **extra,
        }
    )


def _start(runner, **extra):
    case, _ = runner.cases.start_case(
        workflow={"id": "claim", "revision": 1},
        rule_set=None,
        inputs=dict(CLAIM_INPUTS),
        identifiers={},
        started_by=WHO,
        **extra,
    )
    runner.cases.update_meta(case["caseId"], ruleSet={"id": "hpm", "revision": 1})
    return case["caseId"]


def _lookup(runner, case_id):
    _run(
        runner,
        case_id,
        "lookup",
        {"service": "accumulator"},
        {"policyNumber": "HPM-1", "on": ON},
        "totals",
    )


def _accumulate(runner, case_id, deltas, step_id, entered):
    out = _run(runner, case_id, "accumulate", {}, deltas, step_id, enteredTime=entered)
    assert out["status"] == "ok", out


def _close(runner, case_id):
    out = _run(
        runner,
        case_id,
        "verdict",
        {"verdict": "approve", "label": "Approve"},
        {"amount": "150"},
        "pay",
    )
    assert out["status"] == "ok"


def _closed_case(runner, **extra):
    """A case that applied at two accumulate steps, then reached its verdict."""
    case_id = _start(runner, **extra)
    _lookup(runner, case_id)
    _accumulate(runner, case_id, {"deductible": "100", "limit": "100"}, "first", "t1")
    _accumulate(runner, case_id, {"limit": "50"}, "second", "t2")
    _close(runner, case_id)
    return case_id


def _totals(runner):
    return runner.policies.read("HPM-1", ON, ["deductible", "limit"])["values"]


def _of_type(runner, case_id, kind):
    return [e for e in runner.cases.events(case_id) if e["type"] == kind]


# --- reverseCaseVerdict ----------------------------------------------------------------


def test_reversal_restores_the_totals_and_records_the_reason_once(world):
    runner, api = world
    case_id = _closed_case(runner)
    # Another case's write to the same total stays.
    other = _start(runner)
    _lookup(runner, other)
    _accumulate(runner, other, {"limit": "7"}, "first", "o1")
    assert _totals(runner) == {"deductible": "100", "limit": "157"}

    out = api.call(
        ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "claim withdrawn"}
    )
    assert out["alreadyReversed"] is False and out["status"] == "reversed"
    assert out["totals"] == [
        {
            "policyNumber": "HPM-1",
            "periodStart": "2026-01-01",
            "reversed": {"deductible": "100", "limit": "150"},
        }
    ]
    assert _totals(runner) == {"deductible": "0", "limit": "7"}
    (event,) = _of_type(runner, case_id, "verdict_reversed")
    assert event["seq"] == out["seq"]
    assert event["actor"] == ADMIN.actor()
    assert event["output"]["reason"] == "claim withdrawn"
    assert event["summary"] == "Verdict reversed by an administrator"
    assert fold(runner.cases.events(case_id))["verdict"]["status"] == "reversed"
    summary = api.call(ADMIN, "getCase", {"caseId": case_id})
    assert summary["verdict"]["status"] == "reversed"

    # A second call reverses nothing more and says so.
    again = api.call(
        ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "again"}
    )
    assert again["alreadyReversed"] is True and again["totals"] == []
    assert _totals(runner) == {"deductible": "0", "limit": "7"}
    assert len(_of_type(runner, case_id, "verdict_reversed")) == 1


def test_a_reversal_interrupted_after_the_totals_records_its_event_on_retry(
    world, monkeypatch
):
    runner, api = world
    case_id = _closed_case(runner)
    real = runner.cases.append_event_once

    def crash(*args, **kwargs):
        raise RuntimeError("the function died")

    monkeypatch.setattr(runner.cases, "append_event_once", crash)
    with pytest.raises(RuntimeError):
        api.call(ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "r"})
    assert _totals(runner) == {"deductible": "0", "limit": "0"}
    monkeypatch.setattr(runner.cases, "append_event_once", real)
    out = api.call(ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "r"})
    # The retry finds no entries left to take off, and records the reversal.
    assert out["alreadyReversed"] is False and out["totals"] == []
    assert _totals(runner) == {"deductible": "0", "limit": "0"}
    assert len(_of_type(runner, case_id, "verdict_reversed")) == 1


def test_a_case_whose_entries_the_per_case_code_wrote_is_reversed(world):
    """A case from before entries were keyed per visit: one entry under the bare case
    id, and an ``accumulator_applied`` event that does not name its policy."""
    runner, api = world
    case_id = _start(runner)
    _lookup(runner, case_id)
    _run(runner, case_id, "accumulate", {}, {"limit": "40"}, "first")  # no entry time
    applied = _of_type(runner, case_id, "accumulator_applied")[0]
    item = runner.cases.table.get_item(
        Key={"PK": f"CASE#{case_id}", "SK": f"EV#{applied['seq']:08d}"}
    )["Item"]
    for key in ("policyNumber", "on", "entry"):
        del item["output"][key]
    runner.cases.table.put_item(Item=item)
    _close(runner, case_id)
    entries = runner.policies.read("HPM-1", ON, ["limit"], case_id=case_id)["entries"]
    assert entries["limit"] == {case_id: "40"}

    out = api.call(ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "r"})
    assert out["totals"][0]["reversed"] == {"limit": "40"}
    assert _totals(runner)["limit"] == "0"


def test_a_case_that_wrote_no_totals_records_the_reversal_only(world):
    runner, api = world
    case_id = _start(runner)
    _close(runner, case_id)
    out = api.call(ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "r"})
    assert out["totals"] == [] and out["alreadyReversed"] is False
    assert len(_of_type(runner, case_id, "verdict_reversed")) == 1


@pytest.mark.parametrize("principal", [AUTHOR, VIEWER, CONFIRMER, STARTER])
def test_only_an_admin_may_reverse(world, principal):
    runner, api = world
    case_id = _closed_case(runner)
    with pytest.raises(wf.Unauthorized):
        api.call(principal, "reverseCaseVerdict", {"caseId": case_id, "reason": "r"})
    assert _totals(runner) == {"deductible": "100", "limit": "150"}
    assert _of_type(runner, case_id, "verdict_reversed") == []


def test_reversal_needs_a_reason(world):
    runner, api = world
    case_id = _closed_case(runner)
    for args in ({"caseId": case_id}, {"caseId": case_id, "reason": "  "}):
        with pytest.raises(wf.BadRequest, match="reason"):
            api.call(ADMIN, "reverseCaseVerdict", args)
    assert _totals(runner) == {"deductible": "100", "limit": "150"}


@pytest.mark.parametrize("op", ["reverseCaseVerdict", "confirmCaseVerdict"])
def test_a_running_case_is_refused(world, op):
    runner, api = world
    case_id = _start(runner)
    _lookup(runner, case_id)
    _accumulate(runner, case_id, {"limit": "10"}, "first", "t1")
    with pytest.raises(wf.Conflict, match="still running"):
        api.call(ADMIN, op, {"caseId": case_id, "reason": "r"})
    runner.cases.set_status(case_id, "waiting")
    with pytest.raises(wf.Conflict, match="still waiting"):
        api.call(ADMIN, op, {"caseId": case_id, "reason": "r"})
    assert _totals(runner)["limit"] == "10"


@pytest.mark.parametrize("op", ["reverseCaseVerdict", "confirmCaseVerdict"])
def test_a_case_without_a_verdict_is_refused(world, op):
    """A failed case ended without one; its deltas, if any, stay as applied."""
    runner, api = world
    case_id = _start(runner)
    _lookup(runner, case_id)
    _accumulate(runner, case_id, {"limit": "10"}, "first", "t1")
    runner.cases.set_status(case_id, "failed")
    with pytest.raises(wf.Conflict, match="no verdict"):
        api.call(ADMIN, op, {"caseId": case_id, "reason": "r"})
    assert _totals(runner)["limit"] == "10"


@pytest.mark.parametrize("op", ["reverseCaseVerdict", "confirmCaseVerdict"])
def test_a_calibration_case_is_refused(world, op):
    runner, api = world
    case_id, _ = runner.cases.start_case(
        workflow={"id": "claim", "revision": 1},
        rule_set=None,
        inputs=dict(CLAIM_INPUTS),
        identifiers={},
        started_by=WHO,
        test=True,
        calibration={"runId": "cr-1", "name": "one"},
        expires_at=2_000_000_000,
    )
    case_id = case_id["caseId"]
    runner.cases.set_status(case_id, "closed", verdict={"verdict": "approve"})
    with pytest.raises(wf.Conflict, match="calibration case"):
        api.call(ADMIN, op, {"caseId": case_id, "reason": "r"})


def test_a_test_case_is_reversed_because_it_wrote_the_live_totals(world):
    """A test case that is not a calibration case runs against the policies table, so
    its deltas are real and an Admin can take them back off."""
    runner, api = world
    case_id = _closed_case(runner, test=True)
    assert _totals(runner) == {"deductible": "100", "limit": "150"}
    api.call(ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "a test"})
    assert _totals(runner) == {"deductible": "0", "limit": "0"}


def test_an_unknown_case_is_not_found(world):
    _, api = world
    with pytest.raises(wf.NotFound):
        api.call(ADMIN, "reverseCaseVerdict", {"caseId": "c-none", "reason": "r"})


# --- confirmCaseVerdict ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("principal", "summary"),
    [
        (ADMIN, "Verdict confirmed by an administrator"),
        (CONFIRMER, "Verdict confirmed by the claim system"),
    ],
)
def test_confirmation_is_recorded_once_and_changes_no_total(world, principal, summary):
    runner, api = world
    case_id = _closed_case(runner)
    before = runner.policies.read("HPM-1", ON, ["deductible", "limit"])
    out = api.call(principal, "confirmCaseVerdict", {"caseId": case_id})
    assert out["alreadyConfirmed"] is False and out["status"] == "confirmed"
    (event,) = _of_type(runner, case_id, "verdict_confirmed")
    assert event["seq"] == out["seq"] and event["actor"] == principal.actor()
    assert event["summary"] == summary
    assert fold(runner.cases.events(case_id))["verdict"]["status"] == "confirmed"
    assert runner.cases.get_case(case_id)["verdict"]["status"] == "confirmed"
    again = api.call(principal, "confirmCaseVerdict", {"caseId": case_id})
    assert again["alreadyConfirmed"] is True and again["seq"] is None
    assert len(_of_type(runner, case_id, "verdict_confirmed")) == 1
    # Neither totals nor their versions moved.
    assert runner.policies.read("HPM-1", ON, ["deductible", "limit"]) == before


@pytest.mark.parametrize("principal", [AUTHOR, VIEWER, STARTER])
def test_confirmation_is_refused_to_other_callers(world, principal):
    runner, api = world
    case_id = _closed_case(runner)
    with pytest.raises(wf.Unauthorized):
        api.call(principal, "confirmCaseVerdict", {"caseId": case_id})
    assert _of_type(runner, case_id, "verdict_confirmed") == []


def test_a_confirmed_verdict_can_be_reversed_but_not_the_other_way(world):
    runner, api = world
    case_id = _closed_case(runner)
    api.call(CONFIRMER, "confirmCaseVerdict", {"caseId": case_id})
    api.call(ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "reopened"})
    assert _totals(runner) == {"deductible": "0", "limit": "0"}
    assert runner.cases.get_case(case_id)["verdict"]["status"] == "reversed"
    with pytest.raises(wf.Conflict, match="was reversed"):
        api.call(CONFIRMER, "confirmCaseVerdict", {"caseId": case_id})


def test_a_concurrent_writer_between_read_and_write_is_retried(world, monkeypatch):
    """The event, the counter and the marker are one transaction conditional on the
    counter: an event landing in between makes it read again, not write over it."""
    runner, api = world
    case_id = _closed_case(runner)
    real_get = runner.cases.table.get_item
    client = runner.cases.table.meta.client
    real_transact = client.transact_write_items
    raced, attempts = [], []

    def get_then_race(**kwargs):
        item = real_get(**kwargs)
        # The consistent META read append_event_once makes, once.
        if kwargs["Key"]["SK"] == "META" and kwargs.get("ConsistentRead") and not raced:
            raced.append(1)
            runner.cases.append_event(case_id, "error", actor=WHO, output={})
        return item

    def counted(**kwargs):
        attempts.append(1)
        return real_transact(**kwargs)

    monkeypatch.setattr(runner.cases.table, "get_item", get_then_race)
    monkeypatch.setattr(client, "transact_write_items", counted)
    out = api.call(ADMIN, "confirmCaseVerdict", {"caseId": case_id})
    monkeypatch.setattr(runner.cases.table, "get_item", real_get)
    assert raced == [1] and len(attempts) == 2
    events = runner.cases.events(case_id)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert events[-1]["type"] == "verdict_confirmed" and events[-1]["seq"] == out["seq"]
    assert events[-2]["type"] == "error"


def test_a_reversal_landing_after_the_confirmation_check_still_wins(world, monkeypatch):
    """The confirmation's write is conditional on no reversal marker, not only on the
    events it read before."""
    runner, api = world
    case_id = _closed_case(runner)
    real_events = runner.cases.events
    reversed_once = []

    def events_then_reverse(cid, **kwargs):
        out = real_events(cid, **kwargs)
        if not reversed_once:
            reversed_once.append(1)
            api.call(ADMIN, "reverseCaseVerdict", {"caseId": case_id, "reason": "r"})
        return out

    monkeypatch.setattr(runner.cases, "events", events_then_reverse)
    with pytest.raises(wf.Conflict, match="was reversed"):
        api.call(CONFIRMER, "confirmCaseVerdict", {"caseId": case_id})
    monkeypatch.setattr(runner.cases, "events", real_events)
    assert _of_type(runner, case_id, "verdict_confirmed") == []
    assert runner.cases.get_case(case_id)["verdict"]["status"] == "reversed"
