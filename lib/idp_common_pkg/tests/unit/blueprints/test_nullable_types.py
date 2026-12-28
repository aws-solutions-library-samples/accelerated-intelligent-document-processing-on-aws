# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A class whose fields use JSON Schema's nullable form becomes a valid blueprint.

22 of the 100 ExtractBench Pro classes declare fields as ``"type": ["string",
"null"]`` (or ``["integer", "null"]``). The blueprint conversion passed the list
through unchanged, so Bedrock Data Automation rejected the blueprint as an invalid
schema (14 of its 18 rejections on that set), and the Textract Insights conversion
raised ``TypeError: unhashable type: 'list'`` before any request was sent. After the
fix, 11 of the 14 classes that crashed are accepted by Textract Insights'
CreateBlueprint; the other 3 exceed its leaf-field limits.

The class below has the shape of ExtractBench Pro's ``investor_report_01``: a list of
objects defined in ``$defs`` whose leaves are nullable.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from idp_common.blueprints.service import BlueprintService, collapse_nullable_types
from idp_common.blueprints.textract_insights import to_textract_schema

CLASS = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "investor_report_01",
    "x-aws-idp-document-type": "investor_report_01",
    "description": "Investor report.",
    "type": "object",
    "properties": {
        "fund_name": {"type": ["string", "null"], "description": "The fund's name."},
        "portfolio_companies": {
            "type": "array",
            "items": {"$ref": "#/$defs/_PortfolioCompany"},
            "description": "One entry per portfolio company of the fund.",
        },
    },
    "$defs": {
        "_PortfolioCompany": {
            "type": "object",
            "properties": {
                "investment_name": {
                    "type": ["string", "null"],
                    "description": "The company's name, exactly as printed.",
                },
                "page_number": {
                    "type": ["integer", "null"],
                    "description": "The 1-based page this instance prints on.",
                },
            },
        }
    },
}


def _list_types(node, path="$"):
    """Every path in ``node`` whose ``type`` is a list."""
    found = []
    if isinstance(node, dict):
        if isinstance(node.get("type"), list):
            found.append(path)
        for key, child in node.items():
            found.extend(_list_types(child, f"{path}.{key}"))
    elif isinstance(node, list):
        for i, child in enumerate(node):
            found.extend(_list_types(child, f"{path}[{i}]"))
    return found


@pytest.fixture
def service():
    with (
        patch("boto3.resource"),
        patch("boto3.client", return_value=MagicMock()),
        patch("idp_common.blueprints.service.ConfigurationManager"),
        patch.dict("os.environ", {"CONFIGURATION_TABLE_NAME": "test-config-table"}),
    ):
        yield BlueprintService(
            dataAutomationProjectArn="arn:aws:bedrock:us-west-2:123456789012:project/p"
        )


@pytest.mark.unit
class TestCollapseNullableTypes:
    @pytest.mark.parametrize(
        ("declared", "collapsed"),
        [
            (["string", "null"], "string"),
            (["null", "number"], "number"),
            (["integer", "null"], "integer"),
            (["array", "null"], "array"),
            (["string", "number"], "string"),
            (["null"], "string"),
            ("string", "string"),
        ],
    )
    def test_a_type_becomes_one_name(self, declared, collapsed):
        node = {"type": declared}
        collapse_nullable_types(node)
        assert node["type"] == collapsed

    def test_it_reaches_every_level(self):
        node = {
            "properties": {"a": {"type": ["string", "null"]}},
            "$defs": {
                "d": {"properties": {"b": {"items": {"type": ["number", "null"]}}}}
            },
        }
        collapse_nullable_types(node)
        assert _list_types(node) == []


@pytest.mark.unit
class TestTheBlueprintConversion:
    def test_the_bda_blueprint_has_one_type_per_field(self, service):
        blueprint = service._transform_json_schema_to_bedrock_blueprint(CLASS)
        assert _list_types(blueprint) == []
        assert blueprint["properties"]["fund_name"]["type"] == "string"
        company = blueprint["definitions"]["_PortfolioCompany"]["properties"]
        assert company["investment_name"]["type"] == "string"
        assert company["page_number"]["type"] == "number", (
            "the nullable integer is collapsed first, then converted like any integer"
        )

    def test_the_input_class_is_not_modified(self, service):
        before = repr(CLASS)
        service._transform_json_schema_to_bedrock_blueprint(CLASS)
        assert repr(CLASS) == before

    def test_the_textract_insights_conversion_no_longer_raises(self, service):
        blueprint = service._transform_json_schema_to_bedrock_blueprint(CLASS)
        native = to_textract_schema(blueprint)
        assert _list_types(native) == []
        assert (
            native["$defs"]["_PortfolioCompany"]["properties"]["page_number"]["type"]
            == "number"
        )

    def test_the_textract_insights_conversion_tolerates_a_list_type_itself(self):
        native = to_textract_schema(
            {
                "class": "c",
                "description": "d",
                "type": "object",
                "properties": {
                    "v": {
                        "type": ["string", "null"],
                        "inferenceType": "explicit",
                        "instruction": "x",
                    }
                },
            }
        )
        assert native["properties"]["v"]["type"] == "string"
