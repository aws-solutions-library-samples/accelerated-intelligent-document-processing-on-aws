# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The step runner, one kind at a time, against moto tables and recorded engine answers."""

import json
from decimal import Decimal
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from moto import mock_aws
from pydantic import ValidationError

from idp_common.utils.transient_errors import is_transient_error
from idp_common.workflows.cases import CaseStore, fold
from idp_common.workflows.definitions import DefinitionNotFound, DefinitionStore
from idp_common.workflows.documents import MAX_OUTPUT_BYTES
from idp_common.workflows.models import (
    RuleSet,
    WorkflowDefinition,
    parse_rule_set,
    unshipped_steps,
    validate_definition,
    validate_rule_set,
)
from idp_common.workflows.policies import AccumulatorConflict, PolicyStore
from idp_common.workflows.steps import StepRunner, VerdictRefused

from .workflow_fixtures import (
    CLAIM_INPUTS,
    GoldenEngine,
    claim_definition,
    emitted,
    make_table,
    parameters_rule_set,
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
    assert out["reason"] == "the policy was not found"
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


# --- record lookups ----------------------------------------------------------------------

INPUT_BUCKET = "idp-input"
LOADS = "workflow-records/tms/loads/"


@pytest.fixture
def records(world):
    """The world with a versioned InputBucket the runner reads records from."""
    runner, _ = world
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket=INPUT_BUCKET)
    s3.put_bucket_versioning(
        Bucket=INPUT_BUCKET, VersioningConfiguration={"Status": "Enabled"}
    )
    runner.s3, runner.input_bucket = s3, INPUT_BUCKET
    return runner, s3


def _put(s3, key, body):
    return s3.put_object(Bucket=INPUT_BUCKET, Key=key, Body=body)["VersionId"]


def _read_load(runner, case_id, args=None, step_id="load"):
    return _step(
        runner,
        case_id,
        "lookup",
        {"service": "record", "prefix": LOADS},
        {"id": "48213"} if args is None else args,
        step_id=step_id,
    )


def _record_results(runner, case_id):
    return [
        e["output"]
        for e in runner.cases.events(case_id)
        if e["type"] == "lookup_result"
    ]


def test_a_record_lookup_validates_and_runs_and_a_cases_lookup_still_does_not():
    data = claim_definition()
    data["steps"].insert(
        1,
        {
            "id": "read_load",
            "type": "lookup",
            "service": "record",
            "prefix": LOADS,
            "args": "{% {'id': $input.load_number} %}",
            "onNotFound": "decline",
            "export": {"as": "{% $merge([$context, {'load': $output}]) %}"},
        },
    )
    parsed = WorkflowDefinition.model_validate(data)
    assert validate_definition(parsed) == []
    assert unshipped_steps(parsed) == {}
    data["steps"][1].update(service="cases", prefix="")
    assert list(unshipped_steps(WorkflowDefinition.model_validate(data))) == [
        "read_load"
    ]


def test_a_record_lookup_returns_the_record_and_records_the_version_it_read(records):
    runner, s3 = records
    case_id = _case(runner, rule_set_bound=False)
    first = _put(
        s3,
        LOADS + "48213.json",
        b'{"loadNumber": "48213", "rate": "1850.00", "fuelSurcharge": 0.42, '
        b'"miles": 410, "stops": [{"city": "Reno"}]}',
    )
    out = _read_load(runner, case_id)
    # As a policy record reads: a number with a fraction is decimal text.
    assert out == {
        "status": "ok",
        "output": {
            "loadNumber": "48213",
            "rate": "1850.00",
            "fuelSurcharge": "0.42",
            "miles": 410,
            "stops": [{"city": "Reno"}],
        },
    }
    assert _record_results(runner, case_id) == [
        {
            "service": "record",
            "found": True,
            "key": LOADS + "48213.json",
            "versionId": first,
        }
    ]
    # The file can change between two steps; each read names the version it read.
    second = _put(s3, LOADS + "48213.json", b'{"rate": "1900.00"}')
    again = _read_load(runner, case_id, step_id="again")
    assert again["output"] == {"rate": "1900.00"}
    versions = [r["versionId"] for r in _record_results(runner, case_id)]
    assert versions == [first, second] and first != second


def test_a_missing_record_is_not_found_and_names_the_key_it_looked_for(records):
    runner, _ = records
    case_id = _case(runner, rule_set_bound=False)
    out = _read_load(runner, case_id, {"id": "99999"})
    assert out == {
        "status": "not_found",
        "output": {},
        "reason": "the record was not found",
    }
    assert _record_results(runner, case_id) == [
        {"service": "record", "found": False, "key": LOADS + "99999.json"}
    ]


@pytest.mark.parametrize("args", [{}, {"id": ""}, {"id": "  "}, {"id": None}])
def test_a_record_lookup_without_an_id_is_information_not_found(records, args):
    runner, _ = records
    out = _read_load(runner, _case(runner, rule_set_bound=False), args)
    assert out["status"] == "info_not_found"
    assert out["missing"] == [{"item": "id", "required_by": "load"}]


@pytest.mark.parametrize(
    "record_id", ["../48213", "tms/48213", "48\\213", "..", "4\x07"]
)
def test_an_id_that_is_not_one_key_segment_refers_without_a_read(records, record_id):
    runner, s3 = records
    _put(s3, "workflow-records/tms/48213.json", b"{}")
    runner.s3 = MagicMock(wraps=s3)
    case_id = _case(runner, rule_set_bound=False)
    out = _read_load(runner, case_id, {"id": record_id})
    assert out["status"] == "refer"
    assert out["reason"].startswith("the record id ")
    runner.s3.get_object.assert_not_called()
    assert _record_results(runner, case_id) == []


@pytest.mark.parametrize(
    "body, problem",
    [
        (b"[1, 2]", "is not a JSON object"),
        (b'"48213"', "is not a JSON object"),
        (b"rate: 1850", "is not JSON"),
        (b'{"rate": NaN}', "is not JSON"),
    ],
)
def test_a_record_that_is_not_a_json_object_refers(records, body, problem):
    runner, s3 = records
    _put(s3, LOADS + "48213.json", body)
    case_id = _case(runner, rule_set_bound=False)
    out = _read_load(runner, case_id)
    assert out["status"] == "refer"
    assert out["reason"] == f"the record of load {problem}"
    last = runner.cases.events(case_id)[-1]
    assert last["type"] == "error" and last["output"]["code"] == "StepRefused"
    assert _record_results(runner, case_id) == []


@pytest.mark.parametrize(
    "body",
    [
        # A file over the limit, refused before its body is read, though the record
        # in it would fit.
        b'{"rate": "1850.00"' + b" " * MAX_OUTPUT_BYTES + b"}",
        # A small file whose numbers, written out, are over it.
        b'{"n": [' + b",".join([b"1e300"] * 1000) + b"]}",
    ],
    ids=["file", "output"],
)
def test_a_record_too_large_for_a_step_result_refers(records, body):
    runner, s3 = records
    _put(s3, LOADS + "48213.json", body)
    case_id = _case(runner, rule_set_bound=False)
    out = _read_load(runner, case_id)
    assert out["status"] == "refer"
    assert out["reason"] == (
        "the record of load is larger than a step result can hold "
        f"({MAX_OUTPUT_BYTES} bytes)"
    )
    assert _record_results(runner, case_id) == []


def test_a_throttled_record_read_is_raised_for_the_state_machine_to_retry(records):
    runner, s3 = records
    case_id = _case(runner, rule_set_bound=False)
    with Stubber(s3) as stub:
        stub.add_client_error(
            "get_object", service_error_code="SlowDown", http_status_code=503
        )
        with pytest.raises(ClientError) as raised:
            _read_load(runner, case_id)
    # The handler re-raises it as TransientError, which the compiled Retry lists.
    assert is_transient_error(raised.value)
    assert _types(runner, case_id)[-1] == "step_started"


# --- a record that names the case's rule set -----------------------------------------

CLINICS = "workflow-records/clinics/"


def _put_clinic(s3, record_id="c-17", **record):
    body = json.dumps({"name": "Northside Clinic", **record}).encode()
    return _put(s3, f"{CLINICS}{record_id}.json", body)


def _read_clinic(runner, case_id, record_id="c-17"):
    return _step(
        runner,
        case_id,
        "lookup",
        {"service": "record", "prefix": CLINICS},
        {"id": record_id},
        step_id="clinic",
    )


def test_a_record_that_names_a_rule_set_binds_the_case_as_a_policy_does(records):
    runner, s3 = records
    case_id = _case(runner, rule_set_bound=False)
    version = _put_clinic(
        s3, ruleSet={"id": "hpm"}, declarations={"deductible_annual": "300.00"}
    )
    out = _read_clinic(runner, case_id)
    assert out == {
        "status": "ok",
        "output": {
            "name": "Northside Clinic",
            "declarations": {"deductible_annual": "300.00"},
            "ruleSet": {"id": "hpm", "revision": 1},
            "terms": {
                "deductible_annual": "300.00",  # the record's declaration
                "annual_limit": "15000.00",
                "reimbursement_rate": "90",
            },
        },
    }
    assert _record_results(runner, case_id) == [
        {
            "service": "record",
            "found": True,
            "key": CLINICS + "c-17.json",
            "versionId": version,
            "ruleSet": {"id": "hpm", "revision": 1},
            "parameters": {
                "deductible_annual": {
                    "value": "300.00",
                    "source": "lookup",
                    "field": "declarations.deductible_annual",
                },
                "annual_limit": {"value": "15000.00", "source": "document"},
                "reimbursement_rate": {"value": "90", "source": "document"},
            },
        }
    ]
    assert runner.cases.get_case(case_id)["ruleSet"] == {"id": "hpm", "revision": 1}
    assert fold(runner.cases.events(case_id))["ruleSet"] == {"id": "hpm", "revision": 1}
    # A decision on the rule set's model now runs.
    decision = _step(
        runner,
        case_id,
        "decision",
        {"model": "ruleset:claim-assessment", "decisions": ["Coverage"]},
        {"Category": "dental_illness", "Parameters": out["output"]["terms"]},
    )
    assert decision["status"] == "ok"


def test_a_record_binds_the_live_revision_or_the_one_it_names(records):
    runner, s3 = records
    document = rule_set()
    document["terms"]["annual_limit"]["value"] = "20000.00"
    _approve_rule_set(runner, document)  # revision 2, now live
    _put_clinic(s3, ruleSet={"id": "hpm"})
    live = _read_clinic(runner, _case(runner, rule_set_bound=False))["output"]
    assert live["ruleSet"] == {"id": "hpm", "revision": 2}
    assert live["terms"]["annual_limit"] == "20000.00"
    _put_clinic(s3, ruleSet={"id": "hpm", "revision": 1})
    case_id = _case(runner, rule_set_bound=False)
    named = _read_clinic(runner, case_id)["output"]
    assert named["ruleSet"] == {"id": "hpm", "revision": 1}
    assert named["terms"]["annual_limit"] == "15000.00"
    assert runner.cases.get_case(case_id)["ruleSet"] == {"id": "hpm", "revision": 1}


@pytest.mark.parametrize(
    "reference, reason",
    [
        (
            {"id": "hpm", "revision": 2},
            "the record's rule set hpm revision 2 is draft, not approved",
        ),
        ({"id": "nope"}, "the record's rule set nope does not exist"),
    ],
)
def test_a_record_naming_a_draft_or_an_unknown_rule_set_refers(
    records, reference, reason
):
    runner, s3 = records
    runner.definitions.put_draft("ruleSet", rule_set(), author=WHO)  # revision 2
    _put_clinic(s3, ruleSet=reference)
    case_id = _case(runner, rule_set_bound=False)
    out = _read_clinic(runner, case_id)
    assert out["status"] == "refer" and out["reason"] == reason
    assert _record_results(runner, case_id) == []
    assert not runner.cases.get_case(case_id).get("ruleSet")


def test_a_record_naming_another_rule_set_than_the_case_refers(records):
    runner, s3 = records
    case_id = _case(runner)
    runner.cases.update_meta(case_id, ruleSet={"id": "hpm", "revision": 9})
    _put_clinic(s3, ruleSet={"id": "hpm"})
    out = _read_clinic(runner, case_id)
    assert out["status"] == "refer"
    assert out["reason"] == (
        "the case is bound to rule set hpm revision 9, and this record names another"
    )
    assert runner.cases.get_case(case_id)["ruleSet"] == {"id": "hpm", "revision": 9}


def test_a_record_without_a_rule_set_leaves_the_cases_binding_alone(records):
    runner, s3 = records
    case_id = _case(runner)  # bound to hpm revision 1
    version = _put_clinic(s3)
    out = _read_clinic(runner, case_id)
    assert out == {"status": "ok", "output": {"name": "Northside Clinic"}}
    assert _record_results(runner, case_id) == [
        {
            "service": "record",
            "found": True,
            "key": CLINICS + "c-17.json",
            "versionId": version,
        }
    ]
    assert runner.cases.get_case(case_id)["ruleSet"] == {"id": "hpm", "revision": 1}


@pytest.mark.parametrize("reference", [None, {"id": ""}])
def test_a_record_whose_rule_set_names_none_binds_nothing_as_a_policy(
    records, reference
):
    runner, s3 = records
    case_id = _case(runner, rule_set_bound=False)
    _put_clinic(s3, ruleSet=reference)
    out = _read_clinic(runner, case_id)
    assert out["status"] == "ok"
    assert out["output"]["ruleSet"] is None and out["output"]["terms"] == {}
    (read,) = _record_results(runner, case_id)
    assert read["ruleSet"] is None and read["parameters"] == {}
    assert not runner.cases.get_case(case_id).get("ruleSet")


@pytest.mark.parametrize(
    "reference",
    [
        "hpm",
        {"revision": 1},
        {"id": 7},
        {"id": "hpm", "revision": "one"},
        {"id": "hpm", "revision": 1.5},
        {"id": "hpm", "revision": True},
    ],
)
def test_a_record_whose_rule_set_is_not_a_reference_refers(records, reference):
    runner, s3 = records
    _put_clinic(s3, ruleSet=reference)
    case_id = _case(runner, rule_set_bound=False)
    out = _read_clinic(runner, case_id)
    assert out["status"] == "refer"
    assert out["reason"] == "the record's ruleSet is not {id, revision?}"
    assert _record_results(runner, case_id) == []


def test_lookup_parameters_read_the_record_that_binds_the_rule_set(records):
    runner, s3 = records
    document = parameters_rule_set()
    for term in document["terms"].values():
        if term.get("source") == "lookup":
            term["lookup"]["service"] = "record"
    document["terms"]["clinic_name"] = {
        "type": "string",
        "source": "lookup",
        "lookup": {"service": "record", "field": "clinic.name"},
    }
    _approve_rule_set(runner, document)
    _put_clinic(
        s3,
        clinic={"name": "Northside Clinic"},
        declarations={"filing_days": 30},
        ruleSet={"id": "hpm-params"},
    )
    case_id = _case(runner, rule_set_bound=False)
    out = _read_clinic(runner, case_id)
    assert out["output"]["terms"] == {
        "deductible_annual": "100.00",  # the record declares none: the default
        "annual_limit": "15000.00",
        "reimbursement_rate": "90",
        "large_claim_review_over": "5000.00",
        "filing_window_days": 30,
        "clinic_name": "Northside Clinic",
    }
    parameters = _record_results(runner, case_id)[0]["parameters"]
    assert parameters["filing_window_days"] == {
        "value": 30,
        "source": "lookup",
        "field": "declarations.filing_days",
    }
    assert parameters["clinic_name"]["field"] == "clinic.name"
    assert parameters["deductible_annual"]["usedDefault"] is True
    # A record without the field, for a parameter with no default, refers and calls
    # it the record rather than the policy record.
    _put_clinic(s3, "c-18", ruleSet={"id": "hpm-params"})
    out = _read_clinic(runner, _case(runner, rule_set_bound=False), "c-18")
    assert out["status"] == "refer"
    assert out["reason"] == (
        "parameter 'clinic_name' has no value: the record has no clinic.name, and "
        "the rule set gives no default"
    )


# --- parameters ------------------------------------------------------------------------


def _approve_rule_set(runner, document):
    draft = runner.definitions.put_draft("ruleSet", document, author=WHO)
    assert draft["problems"] == []
    runner.definitions.approve(
        "ruleSet",
        document["id"],
        draft["revision"],
        approver=WHO,
        expected_updated_at=draft["updatedAt"],
    )


def _params_policy(runner, number="PRM-1", declarations=None):
    """A policy on the parameters rule set (``hpm-params`` revision 1, approved here
    unless a test approved its own), a case, and the case's policy lookup. Returns
    (case id, the lookup's result); an ``ok`` lookup has bound the case."""
    try:
        runner.definitions.get("ruleSet", "hpm-params")
    except DefinitionNotFound:
        _approve_rule_set(runner, parameters_rule_set())
    runner.policies.put_policy(
        policy(
            policyNumber=number,
            declarations=(
                {"deductible_annual": "250.00"}
                if declarations is None
                else declarations
            ),
            ruleSet={"id": "hpm-params", "revision": 1},
        ),
        by=WHO,
    )
    case_id = _case(runner, rule_set_bound=False)
    out = _step(
        runner, case_id, "lookup", {"service": "policy"}, {"policyNumber": number}
    )
    return case_id, out


def _lookup_event(runner, case_id):
    return next(
        e["output"]
        for e in runner.cases.events(case_id)
        if e["type"] == "lookup_result" and e["output"]["service"] == "policy"
    )


def test_a_policy_lookup_resolves_each_kind_of_parameter_and_records_it(world):
    runner, _ = world
    case_id, out = _params_policy(runner)
    assert out["status"] == "ok"
    # Computed parameters are left to the DMN; every other one has its value.
    assert out["output"]["terms"] == {
        "deductible_annual": "250.00",  # looked up from the policy's declarations
        "annual_limit": "15000.00",  # document
        "reimbursement_rate": "90",  # document
        "large_claim_review_over": "5000.00",  # owner
        "filing_window_days": 90,  # looked up, the record has none: the default
    }
    assert _lookup_event(runner, case_id) == {
        "service": "policy",
        "found": True,
        "ruleSet": {"id": "hpm-params", "revision": 1},
        "parameters": {
            "deductible_annual": {
                "value": "250.00",
                "source": "lookup",
                "field": "declarations.deductible_annual",
            },
            "annual_limit": {"value": "15000.00", "source": "document"},
            "reimbursement_rate": {"value": "90", "source": "document"},
            "large_claim_review_over": {"value": "5000.00", "source": "owner"},
            "filing_window_days": {
                "value": 90,
                "source": "lookup",
                "field": "declarations.filing_days",
                "usedDefault": True,
            },
        },
    }
    # The context the next step reads is the lookup's output, as before.
    assert runner.cases.get_case(case_id)["ruleSet"] == {
        "id": "hpm-params",
        "revision": 1,
    }


def test_a_lookup_parameter_falls_back_to_its_default_and_reads_any_dotted_path(world):
    runner, _ = world
    document = parameters_rule_set()
    document["terms"]["insured_name"] = {
        "type": "string",
        "source": "lookup",
        "lookup": {"service": "policy", "field": "insured.name"},
    }
    _approve_rule_set(runner, document)
    # The record's integer (a DynamoDB number) is the integer parameter's value.
    case_id, out = _params_policy(runner, declarations={"filing_days": 30})
    terms = out["output"]["terms"]
    assert terms["deductible_annual"] == "100.00"  # no declaration: the default
    assert terms["filing_window_days"] == 30
    assert terms["insured_name"] == "Biscuit"
    parameters = _lookup_event(runner, case_id)["parameters"]
    assert parameters["deductible_annual"] == {
        "value": "100.00",
        "source": "lookup",
        "field": "declarations.deductible_annual",
        "usedDefault": True,
    }
    assert "usedDefault" not in parameters["filing_window_days"]


def test_a_lookup_parameter_with_no_value_and_no_default_refers_naming_it(world):
    runner, _ = world
    document = parameters_rule_set()
    del document["terms"]["deductible_annual"]["value"]
    _approve_rule_set(runner, document)
    case_id, out = _params_policy(runner, declarations={})
    assert out["status"] == "refer"
    assert out["reason"] == (
        "parameter 'Annual deductible' has no value: the policy record has no "
        "declarations.deductible_annual, and the rule set gives no default"
    )
    events = runner.cases.events(case_id)
    assert events[-1]["type"] == "error"
    assert events[-1]["output"]["message"] == out["reason"]
    assert "lookup_result" not in [e["type"] for e in events]
    assert not runner.cases.get_case(case_id).get("ruleSet")


def test_an_overridden_lookup_with_no_declaration_and_no_default_refers(world):
    runner, _ = world
    document = parameters_rule_set()
    del document["terms"]["deductible_annual"]["value"]
    document["declarationsOverride"] = ["deductible_annual"]
    _approve_rule_set(runner, document)
    _, out = _params_policy(runner, declarations={})
    assert out["status"] == "refer"
    assert out["reason"].startswith("parameter 'Annual deductible' has no value")


def test_a_parameter_with_no_label_is_named_by_its_key(world):
    runner, _ = world
    document = parameters_rule_set()
    term = document["terms"]["filing_window_days"]
    del term["value"], term["label"]
    _approve_rule_set(runner, document)
    _, out = _params_policy(runner)
    assert out["status"] == "refer"
    assert out["reason"].startswith("parameter 'filing_window_days' has no value")


def test_a_looked_up_value_of_another_type_refers_without_quoting_it(world):
    runner, _ = world
    _, out = _params_policy(runner, declarations={"deductible_annual": "a lot"})
    assert out["status"] == "refer"
    assert out["reason"] == (
        "parameter 'Annual deductible': the policy record's "
        "declarations.deductible_annual is not a money value"
    )
    assert "a lot" not in out["reason"]


def test_no_log_line_carries_a_parameter_value(world, caplog):
    runner, _ = world
    caplog.set_level("DEBUG", logger="idp_common")
    _params_policy(runner, declarations={"deductible_annual": "7777.77"})
    _params_policy(runner, number="PRM-2", declarations={"deductible_annual": "oops"})
    ours = [r for r in caplog.records if r.name.startswith("idp_common")]
    assert any("(lookup): ok" in r.getMessage() for r in ours)
    assert any("(lookup): refer" in r.getMessage() for r in ours)
    text = " ".join(r.getMessage() for r in ours)
    for value in ("7777.77", "oops", "5000.00", "Annual deductible"):
        assert value not in text


def test_a_looked_up_deductible_is_the_accumulator_plan(world):
    runner, _ = world
    case_id, _ = _params_policy(runner)
    out = _step(
        runner,
        case_id,
        "lookup",
        {"service": "accumulator"},
        {"policyNumber": "PRM-1", "on": "2026-03-04"},
        step_id="totals",
    )
    assert out["output"]["accumulators"]["deductible"] == {
        "plan": "250.00",
        "used": "0",
        "remaining": "250.00",
    }
    # A policy with no declaration: the lookup's default is the plan.
    case_id, _ = _params_policy(runner, number="PRM-2", declarations={})
    out = _step(
        runner,
        case_id,
        "lookup",
        {"service": "accumulator"},
        {"policyNumber": "PRM-2", "on": "2026-03-04"},
        step_id="totals",
    )
    assert out["output"]["accumulators"]["deductible"]["plan"] == "100.00"


def test_todays_rule_set_records_its_terms_as_parameters(world):
    """A rule set written before parameters: the same terms, and the event says the
    overridden deductible came from the policy's declarations."""
    runner, _ = world
    case_id = _case(runner, rule_set_bound=False)
    _step(runner, case_id, "lookup", {"service": "policy"}, {"policyNumber": "HPM-1"})
    assert _lookup_event(runner, case_id)["parameters"] == {
        "deductible_annual": {
            "value": "250.00",
            "source": "lookup",
            "field": "declarations.deductible_annual",
        },
        "annual_limit": {"value": "15000.00", "source": "document"},
        "reimbursement_rate": {"value": "90", "source": "document"},
    }
    runner.policies.put_policy(policy(policyNumber="HPM-3", declarations={}), by=WHO)
    case_id = _case(runner, rule_set_bound=False)
    out = _step(
        runner, case_id, "lookup", {"service": "policy"}, {"policyNumber": "HPM-3"}
    )
    assert out["output"]["terms"]["deductible_annual"] == "100.00"
    assert _lookup_event(runner, case_id)["parameters"]["deductible_annual"] == {
        "value": "100.00",
        "source": "lookup",
        "field": "declarations.deductible_annual",
        "usedDefault": True,
    }


def test_a_decision_reads_the_parameters_as_feel_numbers(world):
    runner, engine = world
    case_id, lookup = _params_policy(runner)
    step = {"model": "ruleset:claim-assessment", "decisions": ["Payable amount"]}
    out = _step(
        runner,
        case_id,
        "decision",
        step,
        {"Billed amount": "640", "Parameters": lookup["output"]["terms"]},
        step_id="assess",
    )
    assert out["status"] == "ok"
    assert engine.requests[-1]["context"]["Parameters"] == {
        "deductible_annual": Decimal("250.00"),
        "annual_limit": Decimal("15000.00"),
        "reimbursement_rate": Decimal("90"),
        "large_claim_review_over": Decimal("5000.00"),
        "filing_window_days": 90,
    }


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


# --- accumulate: one entry per visit (R6) ---------------------------------------------


def _accumulate(runner, case_id, deltas, step_id, entered):
    return _step(
        runner, case_id, "accumulate", {}, deltas, step_id=step_id, enteredTime=entered
    )


def _limit_entries(runner, case_id):
    return runner.policies.read("HPM-1", "2026-03-04", ["limit"], case_id=case_id)[
        "entries"
    ]["limit"]


def test_two_accumulate_steps_in_one_case_both_apply(world):
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    first = _accumulate(runner, case_id, {"limit": "100"}, "apply-1", "t1")
    second = _accumulate(runner, case_id, {"limit": "50"}, "apply-2", "t2")
    assert first["output"]["applied"] is True
    # Keyed per case, the second step was skipped as if it were a retry of the first.
    assert second["status"] == "ok" and second["output"]["applied"] is True
    assert second["output"]["accumulators"]["limit"]["used"] == "150"
    assert runner.policies.read("HPM-1", "2026-03-04", ["limit"])["values"] == {
        "limit": "150"
    }
    assert _limit_entries(runner, case_id) == {
        f"{case_id}#apply-1#t1": "100",
        f"{case_id}#apply-2#t2": "50",
    }
    applied = [
        e["output"]
        for e in runner.cases.events(case_id)
        if e["type"] == "accumulator_applied"
    ]
    assert [a["entry"] for a in applied] == [
        f"{case_id}#apply-1#t1",
        f"{case_id}#apply-2#t2",
    ]
    assert {(a["policyNumber"], a["on"]) for a in applied} == {("HPM-1", "2026-03-04")}


def test_a_retried_invoke_of_one_visit_applies_once(world, monkeypatch):
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    assert _accumulate(runner, case_id, {"limit": "100"}, "apply", "t1")["output"][
        "applied"
    ]
    # Another case moves the total before the retry: the retry still recognises its
    # own write instead of refusing it as stale, and writes nothing.
    other = _case(runner)
    _read_totals(runner, other)
    assert _accumulate(runner, other, {"limit": "7"}, "apply", "o1")["status"] == "ok"
    calls = []
    real = runner.policies.apply
    monkeypatch.setattr(
        runner.policies, "apply", lambda *a, **k: calls.append(1) or real(*a, **k)
    )
    again = _accumulate(runner, case_id, {"limit": "100"}, "apply", "t1")
    assert again["status"] == "ok" and again["output"]["applied"] is False
    assert calls == []  # recognised before any write was attempted
    assert again["output"]["accumulators"]["limit"]["used"] == "107"
    read = runner.policies.read("HPM-1", "2026-03-04", ["limit"])
    assert read["values"] == {"limit": "107"} and read["versions"] == {"limit": 2}
    assert _limit_entries(runner, case_id) == {f"{case_id}#apply#t1": "100"}


@pytest.mark.parametrize("read_again", [False, True])
def test_a_revisited_step_applies_again(world, read_again):
    """A loop back to the step enters its state again (a new entry time), with or
    without reading the totals again in between; the stale check must accept both."""
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    _accumulate(runner, case_id, {"limit": "100"}, "apply", "t1")
    if read_again:
        _read_totals(runner, case_id)
        lookup = [
            e for e in runner.cases.events(case_id) if e["type"] == "lookup_result"
        ]
        assert lookup[-1]["output"]["caseEntries"]["limit"] == [f"{case_id}#apply#t1"]
    again = _accumulate(runner, case_id, {"limit": "100"}, "apply", "t2")
    assert again["status"] == "ok" and again["output"]["applied"] is True
    assert runner.policies.read("HPM-1", "2026-03-04", ["limit"])["values"] == {
        "limit": "200"
    }
    assert set(_limit_entries(runner, case_id)) == {
        f"{case_id}#apply#t1",
        f"{case_id}#apply#t2",
    }


def test_a_later_visit_still_refers_on_another_cases_write(world):
    """Own entries are subtracted, another case's are not: the stale check still bites
    with several entries per case."""
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    _accumulate(runner, case_id, {"limit": "100"}, "apply", "t1")
    other = _case(runner)
    _read_totals(runner, other)
    _accumulate(runner, other, {"limit": "5"}, "apply", "o1")
    stale = _accumulate(runner, case_id, {"limit": "1"}, "apply", "t2")
    assert stale["status"] == "refer" and "stale" in stale["reason"]


def test_a_state_machine_without_entry_times_keys_on_the_case_as_before(world):
    """An accumulate invoke with no entry time keys its entry on the bare case id, so
    that case applies once in all."""
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    assert _step(runner, case_id, "accumulate", {}, {"limit": "10"})["output"][
        "applied"
    ]
    second = _step(runner, case_id, "accumulate", {}, {"limit": "5"}, step_id="two")
    assert second["output"]["applied"] is False
    assert _limit_entries(runner, case_id) == {case_id: "10"}


@pytest.mark.parametrize("lookup_kept_entries", [False, True])
def test_a_legacy_entry_is_counted_as_the_cases_own_by_the_stale_check(
    world, lookup_kept_entries
):
    """An entry keyed by the bare case id, read either by a ``lookup_result`` event
    without ``caseEntries`` or by one with it."""
    runner, _ = world
    case_id = _case(runner)
    _read_totals(runner, case_id)
    if not lookup_kept_entries:
        # A lookup_result event without caseEntries.
        events = runner.cases.events(case_id)
        lookup = next(e for e in events if e["type"] == "lookup_result")
        item = runner.cases.table.get_item(
            Key={"PK": f"CASE#{case_id}", "SK": f"EV#{lookup['seq']:08d}"}
        )["Item"]
        del item["output"]["caseEntries"]
        runner.cases.table.put_item(Item=item)
    read = runner.policies.read("HPM-1", "2026-03-04", ["limit"])
    runner.policies.apply(
        "HPM-1",
        "2026-03-04",
        case_id,
        {"limit": "30"},
        expected_versions=read["versions"],
    )
    if lookup_kept_entries:
        _read_totals(runner, case_id)
    out = _accumulate(runner, case_id, {"limit": "5"}, "later", "t9")
    assert out["status"] == "ok" and out["output"]["applied"] is True
    assert _limit_entries(runner, case_id) == {
        case_id: "30",
        f"{case_id}#later#t9": "5",
    }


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
    # The rule set keys the model "claim-assessment"; the engine is sent the name and
    # namespace on the model's definitions element, which is how it finds the model.
    assert engine.requests[-1]["modelName"] == "payable"
    assert engine.requests[-1]["namespace"] == "urn:idp:workflows:test:payable"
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


def test_an_item_that_cannot_be_evaluated_refers_and_records_its_position(world):
    runner, engine = world
    case_id = _case(runner)
    step = {"model": "ruleset:claim-assessment", "decisions": ["Payable amount"]}
    args = {"index": 1, "inputs": {"Billed amount": 640.5}}
    out = _step(runner, case_id, "decision_item", step, args, step_id="lines")
    assert out["status"] == "refer" and "binary floating-point" in out["reason"]
    assert engine.requests == []
    events = runner.cases.events(case_id)
    # An item is not a step: no step_started, and replay leaves decisions alone.
    assert [e["type"] for e in events[1:]] == ["decision_evaluated"]
    assert events[-1]["output"]["item"] == 1
    assert events[-1]["output"]["outcome"] == "refer"
    assert fold(events)["decisions"] == {}


def test_the_step_of_a_decision_with_for_each_names_what_its_items_evaluated(world):
    runner, _ = world
    case_id = _case(runner)
    step = {"model": "ruleset:claim-assessment", "forEach": True}
    items = [
        {"status": "ok", "output": {"A": "1", "B": "2"}},
        {"status": "ok", "output": {"B": "3", "C": "4"}},
    ]
    out = _step(runner, case_id, "decision", step, items, step_id="lines")
    assert out["output"] == [{"A": "1", "B": "2"}, {"B": "3", "C": "4"}]
    event = runner.cases.events(case_id)[-1]
    assert event["output"]["decisionNames"] == ["A", "B", "C"]
    assert "item" not in event["output"]
    assert fold(runner.cases.events(case_id))["decisions"]["lines"] == out["output"]
    # Anything but the list the Map passes on refers.
    out = _step(runner, case_id, "decision", step, {"A": "1"}, step_id="lines")
    assert out["status"] == "refer" and "did not arrive as a list" in out["reason"]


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


@pytest.mark.parametrize(
    "args, missing",
    [
        # A step without missing sends none.
        ({}, []),
        (
            {"missing": [{"item": "invoice", "required_by": "Payable amount"}]},
            [{"item": "invoice", "required_by": "Payable amount"}],
        ),
        # JSONata gives a single match as the object itself.
        (
            {"missing": {"item": "invoice"}},
            [{"item": "invoice", "required_by": "hold"}],
        ),
    ],
)
def test_a_verdict_records_what_is_missing_on_its_event_and_summary(
    world, args, missing
):
    runner, _ = world
    case_id = _case(runner)
    step = {"verdict": "hold", "label": "On hold"}
    out = _step(runner, case_id, "verdict", step, args, step_id="hold")
    assert out["output"]["missing"] == missing
    event = runner.cases.events(case_id)[-1]
    assert (event["type"], event["output"]["missing"]) == ("verdict", missing)
    assert runner.cases.get_case(case_id)["verdict"] == {
        "verdict": "hold",
        "label": "On hold",
        "amount": None,
        "missing": missing,
    }


@pytest.mark.parametrize(
    "missing",
    [
        ["invoice"],
        [{"item": " "}],
        [{"item": "invoice", "required_by": 3}],
        [{"item": "invoice", "reason": "send it"}],
        "invoice",
    ],
)
def test_a_verdict_whose_missing_is_not_a_list_of_items_is_raised_not_written(
    world, missing
):
    runner, _ = world
    case_id = _case(runner)
    with pytest.raises(VerdictRefused, match="the verdict's missing must be a list"):
        _step(runner, case_id, "verdict", {"verdict": "hold"}, {"missing": missing})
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
    summary = runner.cases.get_case(case_id)["verdict"]
    assert summary["missing"] == [{"item": "date", "required_by": "Eligible"}]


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
