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
    RuleSet,
    WorkflowFormatError,
    json_schemas,
    parse_definition,
    parse_rule_set,
    rule_set_issues,
)

from .conftest import model
from .workflow_fixtures import decision_model, parameters_rule_set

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
                "args": "{% {'policyNumber': $input.policy_number} %}",
            },
            {
                "id": "read-bill",
                "type": "run_profile",
                "profile": "pet-vet-bill",
                "document": "{% $input.claim_packet %}",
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
    with pytest.raises(ValidationError) as raised:
        parse_definition(data)
    (error,) = raised.value.errors()
    assert error["msg"] == (
        "expected a JSONata expression written {% … %}, got '$merge([$context])'"
    )


def test_an_unknown_field_is_refused():
    data = _definition()
    data["steps"][0]["lambdaArn"] = "arn:aws:lambda:x"
    with pytest.raises(ValidationError):
        parse_definition(data)


def test_a_verdict_names_what_is_missing_with_an_expression():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft202012Validator(json_schemas()["idp-workflow-1"])
    data = _definition()
    data["steps"][4]["missing"] = "{% [{'item': 'itemised bill'}] %}"
    assert parse_definition(data).steps[4].missing == data["steps"][4]["missing"]
    validator.validate(data)
    # A list written out is data, not an expression.
    data["steps"][4]["missing"] = [{"item": "itemised bill"}]
    with pytest.raises(ValidationError):
        parse_definition(data)
    assert not validator.is_valid(data)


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


# --- parameters (terms with a source) -------------------------------------------------


def _codes(data, requires=None):
    return [
        issue.code for issue in rule_set_issues(RuleSet.model_validate(data), requires)
    ]


def test_a_rule_set_with_every_parameter_source_validates():
    rule_set = parse_rule_set(parameters_rule_set())
    terms = rule_set.terms
    assert [terms[n].source for n in terms] == [
        "lookup",
        "document",
        "document",
        "owner",
        "lookup",
        "computed",
    ]
    assert terms["deductible_annual"].lookup.field == "declarations.deductible_annual"
    assert terms["large_claim_review_over"].set_by == "owner@example.com"
    assert terms["days_since_treatment"].value is None


def test_todays_rule_sets_are_document_parameters_and_still_validate():
    """No source and a cite: document. ``declarationsOverride`` and a cite that is
    required are unchanged."""
    rule_set = parse_rule_set(_rule_set())
    assert {t.source for t in rule_set.terms.values()} == {"document"}
    assert rule_set.terms["deductible_annual"].cite.section == "2.1"
    assert _codes(_rule_set()) == []
    data = _rule_set()
    del data["terms"]["reimbursement_rate"]["cite"]
    with pytest.raises(WorkflowFormatError, match="'reimbursement_rate' has no cite"):
        parse_rule_set(data)


@pytest.mark.parametrize(
    "term, code",
    [
        # document: a value, and a cite with a section.
        ({"type": "money", "cite": {"section": "2.1"}}, "term.missing_value"),
        ({"type": "money", "value": "1", "cite": {"section": ""}}, "term.missing_cite"),
        # owner: a value and a note; a cite is optional.
        ({"type": "money", "source": "owner", "note": "why"}, "term.missing_value"),
        ({"type": "money", "source": "owner", "value": "1"}, "term.missing_note"),
        (
            {"type": "money", "source": "owner", "value": "1", "note": " "},
            "term.missing_note",
        ),
        # lookup: service policy and a dotted field.
        ({"type": "money", "source": "lookup"}, "term.missing_lookup"),
        (
            {
                "type": "money",
                "source": "lookup",
                "lookup": {"service": "crm", "field": "a"},
            },
            "term.lookup_service",
        ),
        (
            {
                "type": "money",
                "source": "lookup",
                "lookup": {"service": "policy", "field": "a.b."},
            },
            "term.lookup_field",
        ),
        (
            {
                "type": "money",
                "source": "lookup",
                "lookup": {"service": "policy", "field": ""},
            },
            "term.lookup_field",
        ),
        # computed: no value, an expression, and a decision of the term's name.
        (
            {"type": "integer", "source": "computed", "value": 1, "expression": "x"},
            "term.computed_value",
        ),
        (
            {"type": "integer", "source": "computed", "expression": " "},
            "term.missing_expression",
        ),
        # A member another source reads.
        (
            {
                "type": "money",
                "value": "1",
                "cite": {"section": "1"},
                "expression": "x",
            },
            "term.unused_member",
        ),
    ],
)
def test_each_source_needs_its_own_members(term, code):
    data = _rule_set()
    data["dmn"]["computed"] = decision_model("extra")
    data["terms"]["extra"] = term
    assert _codes(data) == [code]
    with pytest.raises(WorkflowFormatError, match="'extra'"):
        parse_rule_set(data)


def test_owner_lookup_and_computed_terms_need_no_cite():
    data = _rule_set()
    data["dmn"]["computed"] = decision_model("days")
    data["terms"].update(
        owner={"type": "percent", "source": "owner", "value": "80", "note": "LTV cap"},
        looked={
            "type": "string",
            "source": "lookup",
            "lookup": {"service": "policy", "field": "insured.name"},
        },
        days={"type": "integer", "source": "computed", "expression": "a - b"},
    )
    assert _codes(data) == []


def test_a_computed_term_needs_a_decision_of_its_name_in_some_model():
    data = _rule_set()
    data["terms"]["days"] = {"type": "integer", "source": "computed", "expression": "x"}
    assert _codes(data) == ["term.missing_decision"]
    data["dmn"]["other"] = decision_model("Days", "days_total")
    assert _codes(data) == ["term.missing_decision"]
    data["dmn"]["other"] = decision_model("Days", "days")
    assert _codes(data) == []


@pytest.mark.parametrize(
    "name, ok",
    [
        ("a", True),
        ("deductible_annual", True),
        ("x" * 64, True),
        ("x" * 65, False),
        ("Deductible", False),
        ("deductible-annual", False),
        ("1st_visit", False),
        ("_hidden", False),
    ],
)
def test_term_names_are_lowercase_words(name, ok):
    data = _rule_set()
    data["terms"][name] = {"type": "integer", "value": 1, "cite": {"section": "1"}}
    assert _codes(data) == ([] if ok else ["term.name"])


def test_declarations_override_names_only_a_term_that_reads_the_declaration():
    data = _rule_set()
    # A lookup of the same declaration says the same thing twice: accepted.
    data["terms"]["deductible_annual"].update(
        source="lookup",
        lookup={"service": "policy", "field": "declarations.deductible_annual"},
    )
    assert _codes(data) == []
    data["terms"]["deductible_annual"]["lookup"]["field"] = "declarations.other"
    assert _codes(data) == ["term.override_source"]
    # An owner-set term may be replaced by the policy's declaration.
    data = _rule_set()
    data["terms"]["deductible_annual"].update(source="owner", note="our default")
    assert _codes(data) == []
    data = _rule_set()
    data["terms"]["deductible_annual"] = {
        "type": "money",
        "source": "computed",
        "expression": "x",
    }
    data["dmn"]["computed"] = decision_model("deductible_annual")
    assert _codes(data) == ["term.override_source"]


def test_a_lookup_default_is_typed_like_a_value():
    data = _rule_set()
    data["terms"]["deductible_annual"].update(
        source="lookup",
        lookup={"service": "policy", "field": "declarations.deductible_annual"},
        value=100.5,
    )
    with pytest.raises(ValidationError, match="float"):
        parse_rule_set(data)


def test_requires_accepts_a_parameter_of_any_source_and_still_checks_its_type():
    data = parameters_rule_set()
    requires = Requirements(
        terms={
            "deductible_annual": "money",
            "large_claim_review_over": "money",
            "days_since_treatment": "integer",
        }
    )
    assert _codes(data, requires) == []
    requires = Requirements(terms={"days_since_treatment": "money"})
    assert _codes(data, requires) == ["requires.term_type"]


def test_the_published_schema_validates_a_rule_set_with_parameters():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json_schemas()["idp-ruleset-1"]
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(parameters_rule_set())
    validator.validate(_rule_set())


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
