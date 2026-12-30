# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The DMN model guard refuses models that name code, with the engine's own fixtures."""

import pytest

from idp_common.workflows.dmn_guard import (
    ModelNotIdentified,
    check_model,
    check_models,
    decision_names,
    engine_identity,
    feel_code,
)

from .conftest import model

pytestmark = pytest.mark.unit

MALICIOUS = [
    ("malicious/java-function.dmn", "NON_FEEL_FUNCTION"),
    ("malicious/pmml-function.dmn", "NON_FEEL_FUNCTION"),
    ("malicious/external-feel.dmn", "EXTERNAL_FUNCTION"),
    # A comment between the keyword and its body, a body named by reference, another
    # letter case, and the keyword in a decision table entry.
    ("malicious/external-comment.dmn", "EXTERNAL_FUNCTION"),
    ("malicious/external-line-comment.dmn", "EXTERNAL_FUNCTION"),
    ("malicious/external-by-reference.dmn", "EXTERNAL_FUNCTION"),
    ("malicious/external-uppercase.dmn", "EXTERNAL_FUNCTION"),
    ("malicious/external-in-table.dmn", "EXTERNAL_FUNCTION"),
    ("malicious/external-xml-comment.dmn", "EXTERNAL_FUNCTION"),
    ("malicious/non-feel-language.dmn", "NON_FEEL_LANGUAGE"),
    ("malicious/unterminated-string.dmn", "UNREADABLE_FEEL"),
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


def _literal(text: str, **attributes: str) -> str:
    extra = "".join(f' {k}="{v}"' for k, v in attributes.items())
    return (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="m" '
        'name="m" namespace="urn:test:m"><decision id="d" name="d">'
        f'<variable id="v" name="d"/><literalExpression id="e"{extra}><text>{text}'
        "</text></literalExpression></decision></definitions>"
    )


@pytest.mark.parametrize(
    "text",
    [
        '"an external provider"',  # the word inside a string is data
        'if x = "a \\" external" then 1 else 2',  # an escaped quote stays in the string
        "1 /* external */ + 2",  # and inside a comment it is a remark
        "externality + 1",  # a longer name is not the keyword
    ],
)
def test_the_word_outside_code_is_accepted(text):
    assert check_models({"m": _literal(text)}) == []


def test_prose_in_a_description_or_annotation_is_not_feel():
    xml = (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="m" '
        'name="m" namespace="urn:test:m"><description>Calls no external "service</description>'
        '<decision id="d" name="d"><variable id="v" name="d"/>'
        '<literalExpression id="e"><text>1</text></literalExpression></decision>'
        '<textAnnotation id="a"><text>an external rule, "quoted</text></textAnnotation>'
        "</definitions>"
    )
    assert check_models({"m": xml}) == []


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("1 /* open", "UNREADABLE_FEEL"),
        ("ex\\u0074ernal", "UNREADABLE_FEEL"),
        ("f(1) external", "EXTERNAL_FUNCTION"),
    ],
)
def test_feel_that_cannot_be_read_or_names_the_keyword_is_refused(text, code):
    assert [f.code for f in check_models({"m": _literal(text)})] == [code]


def test_a_feel_expression_language_is_accepted_and_another_is_not():
    feel = "https://www.omg.org/spec/DMN/20230324/FEEL/"
    assert check_models({"m": _literal("1", expressionLanguage=feel)}) == []
    other = check_models({"m": _literal("1", expressionLanguage="urn:other")})
    assert [f.code for f in other] == ["NON_FEEL_LANGUAGE"]


def test_markup_inside_a_text_element_is_refused():
    findings = check_models({"m": _literal("exter<b/>nal {java: {}}")})
    assert "UNREADABLE_FEEL" in {f.code for f in findings}


def test_feel_code_blanks_strings_and_comments():
    code, problem = feel_code('a "s" // c\nb /* d */ c')
    assert problem == ""
    assert code.split() == ["a", "b", "c"]


def test_a_model_with_no_definitions_name_is_refused_naming_its_key():
    for root in (
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="m" '
        'namespace="urn:test:m"/>',
        '<definitions xmlns="https://www.omg.org/spec/DMN/20230324/MODEL/" id="m" '
        'name="  " namespace="urn:test:m"/>',
    ):
        findings = check_models({"cover": root})
        assert [(f.model, f.code) for f in findings] == [("cover", "NO_MODEL_NAME")]
        assert "'cover'" in findings[0].message


def test_two_models_with_one_namespace_and_name_are_refused_naming_both_keys():
    xml = model("payable.dmn")
    findings = check_models({"payable_v1": xml, "payable_v2": xml})
    assert [(f.model, f.code) for f in findings] == [
        ("payable_v2", "DUPLICATE_MODEL_NAME")
    ]
    assert "'payable_v1'" in findings[0].message
    # The same name in another namespace is a different model.
    other = xml.replace(
        'namespace="urn:idp:workflows:test:payable"', 'namespace="urn:test:other"', 1
    )
    assert check_models({"payable_v1": xml, "payable_v2": other}) == []


def test_engine_identity_reads_the_keyed_models_definitions_element():
    xml = model("payable.dmn")
    assert engine_identity({"cover": xml}, "cover") == (
        "urn:idp:workflows:test:payable",
        "payable",
    )
    # A key with no model, or a model that cannot be read, goes to the engine by its
    # key, which refuses it there.
    assert engine_identity({"cover": xml}, "absent") == ("", "absent")
    assert engine_identity({"cover": "not xml"}, "cover") == ("", "cover")
    with pytest.raises(ModelNotIdentified) as nameless:
        engine_identity({"cover": xml.replace(' name="payable"', "", 1)}, "cover")
    assert nameless.value.code == "NO_MODEL_NAME"
    with pytest.raises(ModelNotIdentified) as duplicate:
        engine_identity({"a": xml, "b": xml}, "a")
    assert duplicate.value.code == "DUPLICATE_MODEL_NAME"
    assert str(duplicate.value).endswith("as 'b'")
