# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ExtractBench Pro managed configuration and the generator that writes it.

Each class is one document's own JSON Schema, pinned to that document by file
name and annotated with an evaluation method on every value. The committed file
must also stay in step with the deployer: both name one dataset revision, or the
baselines the deployer writes would be scored against other schemas.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from harness_import import harness_module

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "config_library" / "managed_config" / "extractbenchpro" / "config.yaml"


@pytest.fixture(scope="module")
def gen():
    return harness_module("extractbenchpro_config")


def _case(stem="titration_packet_01", split="charts_and_maps", schema=None):
    schema = schema or {"type": "object", "properties": {"a": {"type": "string"}}}
    return {"id": f"{split}/{stem}", "data_schema": json.dumps(schema)}


def test_annotate_marks_numbers_numeric_and_other_values_exact(gen):
    schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer"},
            "amount": {"type": ["number", "null"]},
            "name": {"type": "string"},
            "flag": {"type": "boolean"},
            "kind": {"enum": ["a", "b"]},
            "rows": {
                "type": "array",
                "items": {"type": "object", "properties": {"x": {"type": "number"}}},
            },
            "tags": {"type": "array", "items": {"type": "string"}},
            "ref": {"$ref": "#/$defs/Thing"},
        },
        "$defs": {"Thing": {"type": "object", "properties": {"y": {"type": "string"}}}},
    }
    gen.annotate(schema)
    p = schema["properties"]
    method = "x-aws-idp-evaluation-method"
    assert p["count"][method] == "NUMERIC_EXACT"
    assert p["amount"][method] == "NUMERIC_EXACT"
    assert p["name"][method] == p["flag"][method] == p["kind"][method] == "EXACT"
    assert p["rows"]["items"]["properties"]["x"][method] == "NUMERIC_EXACT"
    assert p["tags"]["items"][method] == "EXACT"
    assert schema["$defs"]["Thing"]["properties"]["y"][method] == "EXACT"
    for node in (schema, p["rows"], p["rows"]["items"], p["tags"], p["ref"]):
        assert method not in node


def test_annotate_descends_into_a_nullable_object_and_marks_its_values(gen):
    schema = {
        "type": "object",
        "properties": {
            "umbrella": {
                "anyOf": [
                    {"type": "object", "properties": {"limit": {"type": "integer"}}},
                    {"type": "null"},
                ]
            }
        },
    }
    gen.annotate(schema)
    umbrella = schema["properties"]["umbrella"]
    assert "x-aws-idp-evaluation-method" not in umbrella
    limit = umbrella["anyOf"][0]["properties"]["limit"]
    assert limit["x-aws-idp-evaluation-method"] == "NUMERIC_EXACT"


def test_annotate_marks_a_nullable_scalar_as_one_value(gen):
    schema = {"oneOf": [{"type": "number"}, {"type": "null"}]}
    gen.annotate(schema)
    assert schema["x-aws-idp-evaluation-method"] == "NUMERIC_EXACT"
    assert all("x-aws-idp-evaluation-method" not in b for b in schema["oneOf"])


def test_to_class_names_the_document_and_matches_only_its_file(gen):
    cls = gen.to_class(_case())
    assert cls["$id"] == cls["x-aws-idp-document-type"] == "titration_packet_01"
    assert "charts and maps" in cls["description"]
    regex = re.compile(cls["x-aws-idp-document-name-regex"])
    assert regex.search("ExtractBenchPro-Stratified-20261215/titration_packet_01.pdf")
    assert regex.search("titration_packet_01.pdf")
    assert not regex.search("batch/titration_packet_01_x.pdf")
    assert not regex.search("batch/xtitration_packet_01.pdf")


def test_to_class_keeps_the_schemas_own_description(gen):
    schema = {
        "type": "object",
        "description": "A well log.",
        "title": "T",
        "properties": {},
    }
    cls = gen.to_class(_case(schema=schema))
    assert cls["description"] == "A well log." and "title" not in cls


def _committed_classes():
    lines = CONFIG.read_text(encoding="utf-8").splitlines()
    return [json.loads(line[2:]) for line in lines if line.startswith("- {")]


def test_committed_config_names_the_deployers_revision(gen):
    text = CONFIG.read_text(encoding="utf-8")
    assert text.startswith(gen.HEADER.format(revision=gen.pinned_revision()))


def test_committed_config_has_one_pinned_class_per_document():
    classes = _committed_classes()
    stems = [c["x-aws-idp-document-type"] for c in classes]
    assert len(stems) == 100 and len(set(stems)) == 100
    for cls in classes:
        stem = cls["$id"]
        assert cls["x-aws-idp-document-name-regex"] == rf"(^|/){re.escape(stem)}\.pdf$"
        assert cls["type"] == "object" and cls["properties"]


def test_committed_config_fits_the_configuration_table_once_compressed():
    """The stack stores a profile gzipped in one DynamoDB item of at most 400 KB.

    Loaded on a stack on 2026-12-15, the profile merged with the system defaults
    compressed to 142 KB. This checks the profile alone, with room left for the
    defaults the stack merges in.
    """
    import gzip

    import yaml

    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    compressed = len(gzip.compress(json.dumps(data).encode("utf-8")))
    assert compressed < 250 * 1024, f"{compressed:,} bytes"
