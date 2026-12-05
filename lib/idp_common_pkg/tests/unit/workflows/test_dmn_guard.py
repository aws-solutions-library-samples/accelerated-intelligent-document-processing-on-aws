# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The DMN model guard refuses models that name code, with the engine's own fixtures."""

import pytest

from idp_common.workflows.dmn_guard import check_model, check_models, decision_names

from .conftest import model

pytestmark = pytest.mark.unit

MALICIOUS = [
    ("malicious/java-function.dmn", "NON_FEEL_FUNCTION"),
    ("malicious/pmml-function.dmn", "NON_FEEL_FUNCTION"),
    ("malicious/external-feel.dmn", "EXTERNAL_FUNCTION"),
    ("malicious/foreign-import.dmn", "FOREIGN_IMPORT"),
    ("malicious/dtd.dmn", "DTD_REFUSED"),
]


@pytest.mark.parametrize(("fixture", "code"), MALICIOUS)
def test_a_code_bearing_model_is_refused(fixture, code):
    findings = check_models({fixture: model(fixture)})
    assert code in {finding.code for finding in findings}, findings


def test_both_imports_of_the_foreign_import_fixture_are_reported():
    findings = check_models({"m": model("malicious/foreign-import.dmn")})
    assert [f.code for f in findings] == ["FOREIGN_IMPORT", "FOREIGN_IMPORT"]


def test_the_payable_model_is_clean(payable_model):
    assert check_models({"payable": payable_model}) == []


def test_an_import_of_another_model_in_the_revision_is_accepted():
    base = (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="a" name="a" '
        'namespace="urn:test:a"/>'
    )
    importer = (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="b" name="b" '
        'namespace="urn:test:b"><import namespace="urn:test:a" name="a" '
        'importType="https://www.omg.org/spec/DMN/20230324/MODEL/"/></definitions>'
    )
    assert check_models({"a": base, "b": importer}) == []
    # The same import alone names a namespace the revision does not hold.
    assert [f.code for f in check_models({"b": importer})] == ["FOREIGN_IMPORT"]


@pytest.mark.parametrize(
    ("xml", "code"),
    [
        ("", "EMPTY_MODEL"),
        ("not xml", "NOT_XML"),
        ('<definitions xmlns="urn:other" namespace="x"/>', "NOT_DMN"),
        ("<a>" + "x" * (512 * 1024) + "</a>", "MODEL_TOO_LARGE"),
    ],
)
def test_what_is_not_a_dmn_model_is_refused(xml, code):
    assert [f.code for f in check_model("m", xml, frozenset())] == [code]


@pytest.mark.parametrize("kind", ["FEEL", "F", ""])
def test_a_feel_function_is_accepted(kind):
    attribute = f' kind="{kind}"' if kind else ""
    xml = (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="d" name="d" '
        f'namespace="urn:test:d"><businessKnowledgeModel id="k" name="k"><encapsulatedLogic id="l"{attribute}>'
        '<literalExpression id="e"><text>1</text></literalExpression></encapsulatedLogic>'
        "</businessKnowledgeModel></definitions>"
    )
    assert check_model("d", xml, frozenset({"urn:test:d"})) == []


def test_decision_names_lists_every_decision(payable_model):
    assert decision_names(payable_model) == [
        "Deductible applied",
        "After deductible",
        "Reimbursed",
        "Payable amount",
        "Coverage",
        "Days since service",
    ]
