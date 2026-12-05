# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The idp-workflow/1 and idp-ruleset/1 formats: parsing, cross-checks, published schemas."""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from idp_common.workflows.models import (
    EXECUTABLE_STEP_TYPES,
    Requirements,
    WorkflowFormatError,
    json_schemas,
    parse_definition,
    parse_rule_set,
)

from .conftest import model

pytestmark = pytest.mark.unit

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "idp_common/workflows/schemas"


def _definition():
    return {
        "schema": "idp-workflow/1",
        "id": "pet-reimbursement",
        "name": "Pet reimbursement",
        "input": {"schema": {"type": "object", "required": ["claim_packet"]}},
        "requires": {
            "terms": {"deductible_annual": "money", "reimbursement_rate": "percent"},
            "decisions": ["Payable amount"],
        },
        "steps": [
            {
                "id": "policy",
                "type": "lookup",
                "service": "policy",
                "args": "{% {'policyNumber': $states.input.inputs.policy_number} %}",
            },
            {
                "id": "read-bill",
                "type": "run_profile",
                "profile": "pet-vet-bill",
                "document": "{% $states.input.inputs.claim_packet %}",
                "export": {"as": "{% $merge([$context, {'bill': $output}]) %}"},
            },
            {
                "id": "assess",
                "type": "decision",
                "model": "ruleset:claim-assessment",
                "decisions": ["Payable amount"],
                "inputs": "{% {'Billed amount': $context.bill.total} %}",
                "required": ["Payable amount"],
            },
            {
                "id": "route",
                "type": "switch",
                "cases": [
                    {
                        "name": "zero",
                        "when": "{% $context.assess.amount = 0 %}",
                        "then": "decline",
                    }
                ],
                "default": "approve",
            },
            {"id": "decline", "type": "verdict", "verdict": "decline"},
            {
                "id": "approve",
                "type": "verdict",
                "verdict": "approve",
                "amount": "{% $context.assess.amount %}",
            },
        ],
    }


def _rule_set():
    return {
        "schema": "idp-ruleset/1",
        "id": "hpm-complete",
        "policyForm": "HPM-COMPLETE-2026",
        "terms": {
            "deductible_annual": {
                "type": "money",
                "value": "100.00",
                "cite": {"section": "2.1", "page": 3},
            },
            "reimbursement_rate": {
                "type": "percent",
                "value": "90",
                "cite": {"section": "2.2", "page": 3},
            },
            "orthopedic_wait_months": {
                "type": "integer",
                "value": 6,
                "cite": {"section": "5.3"},
            },
        },
        "dmn": {"claim-assessment": model("payable.dmn")},
        "declarationsOverride": ["deductible_annual"],
    }


def _problems(data):
    with pytest.raises(WorkflowFormatError) as raised:
        parse_definition(data)
    return raised.value.problems


def test_a_valid_definition_parses():
    definition = parse_definition(_definition())
    assert definition.id == "pet-reimbursement"
    assert [s.type for s in definition.steps][:3] == [
        "lookup",
        "run_profile",
        "decision",
    ]
    assert definition.steps[1].export.as_.startswith("{%")


def test_duplicate_step_ids_are_reported():
    data = _definition()
    data["steps"][5]["id"] = "decline"
    assert any("used 2 times" in p for p in _problems(data))


def test_a_transfer_to_a_missing_step_is_reported():
    data = _definition()
    data["steps"][3]["cases"][0]["then"] = "nowhere"
    assert any("'nowhere'" in p for p in _problems(data))


def test_a_last_step_that_does_not_end_the_case_is_reported():
    data = _definition()
    data["steps"] = data["steps"][:3]
    assert any("does not end the case" in p for p in _problems(data))


def test_a_decision_naming_an_unknown_model_is_reported():
    data = _definition()
    data["steps"][2]["model"] = "not-here"
    assert any("'not-here'" in p for p in _problems(data))


def test_a_workflow_model_that_names_code_is_refused():
    data = _definition()
    data["models"] = {"bad": model("malicious/java-function.dmn")}
    assert any("NON_FEEL_FUNCTION" in p for p in _problems(data))


def test_a_fork_branch_cannot_end_the_case():
    data = _definition()
    data["steps"].insert(
        0,
        {
            "id": "both",
            "type": "fork",
            "branches": [
                {
                    "name": "a",
                    "steps": [{"id": "a1", "type": "verdict", "verdict": "x"}],
                },
                {
                    "name": "b",
                    "steps": [
                        {
                            "id": "b1",
                            "type": "lookup",
                            "service": "cases",
                            "args": "{% {} %}",
                        }
                    ],
                },
            ],
        },
    )
    assert any("contains a verdict" in p for p in _problems(data))


def test_an_expression_must_be_jsonata_delimited():
    data = _definition()
    data["steps"][1]["export"] = {"as": "$merge([$context])"}
    with pytest.raises(ValidationError, match="JSONata"):
        parse_definition(data)


def test_an_unknown_field_is_refused():
    data = _definition()
    data["steps"][0]["lambdaArn"] = "arn:aws:lambda:x"
    with pytest.raises(ValidationError):
        parse_definition(data)


def test_every_step_type_the_runtime_executes_exists():
    assert EXECUTABLE_STEP_TYPES <= {
        "run_profile",
        "decision",
        "switch",
        "fork",
        "human_task",
        "wait_document",
        "collect_set",
        "lookup",
        "action",
        "agent",
        "accumulate",
        "verdict",
    }


def test_a_valid_rule_set_meets_its_template():
    requires = Requirements.model_validate(_definition()["requires"])
    rule_set = parse_rule_set(_rule_set(), requires)
    assert rule_set.terms["deductible_annual"].value == "100.00"


def test_a_rule_set_missing_a_required_term_or_decision_is_refused():
    data = _rule_set()
    del data["terms"]["reimbursement_rate"]
    requires = Requirements(
        terms={"reimbursement_rate": "percent"}, decisions=["Payable amount"]
    )
    with pytest.raises(WorkflowFormatError, match="reimbursement_rate"):
        parse_rule_set(data, requires)
    with pytest.raises(WorkflowFormatError, match="'Nope'"):
        parse_rule_set(_rule_set(), Requirements(decisions=["Nope"]))


def test_a_mistyped_term_is_refused_against_the_template():
    with pytest.raises(WorkflowFormatError, match="as money"):
        parse_rule_set(_rule_set(), Requirements(terms={"reimbursement_rate": "money"}))


@pytest.mark.parametrize("value", [100.0, True, "ten"])
def test_a_money_term_must_be_an_exact_decimal(value):
    data = _rule_set()
    data["terms"]["deductible_annual"]["value"] = value
    with pytest.raises(ValidationError):
        parse_rule_set(data)


def test_a_declarations_override_must_name_a_term():
    data = _rule_set()
    data["declarationsOverride"] = ["no_such_term"]
    with pytest.raises(WorkflowFormatError, match="no_such_term"):
        parse_rule_set(data)


def test_the_published_json_schemas_match_the_models():
    """``schemas/*.json`` are generated; regenerate with ``python -m idp_common.workflows.schemas``."""
    for name, schema in json_schemas().items():
        committed = json.loads(
            (SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8")
        )
        assert committed == schema, f"{name}.schema.json is stale: regenerate it"


def test_the_published_schema_validates_the_sample_definition():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json_schemas()["idp-workflow-1"]
    jsonschema.Draft202012Validator(schema).validate(copy.deepcopy(_definition()))
