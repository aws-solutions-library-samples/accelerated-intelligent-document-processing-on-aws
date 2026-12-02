# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline checks on config/config.yaml. None of them calls AWS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config" / "config.yaml"
# Optional, filled in by the delivery team: document class -> the field names that
# class must define and require. See expected_fields.example.yaml.
EXPECTED_FIELDS = CONFIG.parent / "expected_fields.yaml"


@pytest.fixture(scope="module")
def config() -> dict[str, Any]:
    data = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{CONFIG} is not a YAML mapping"
    return data


@pytest.fixture(scope="module")
def classes(config: dict[str, Any]) -> list[dict[str, Any]]:
    found = config.get("classes")
    assert isinstance(found, list) and found, "the configuration defines no classes"
    return found


def _class_name(cls: dict[str, Any]) -> str:
    return str(cls.get("x-aws-idp-document-type") or cls.get("$id") or "<unnamed>")


def test_the_configuration_passes_the_accelerators_own_validation() -> None:
    from idp_sdk import IDPClient

    result = IDPClient().config.validate(config_file=str(CONFIG), strict=True)
    assert result.validation_available, result.errors
    assert result.valid, result.errors
    assert not result.unknown_fields, result.unknown_fields
    assert not result.deprecated_fields, result.deprecated_fields


def test_every_class_is_a_json_schema(classes: list[dict[str, Any]]) -> None:
    for cls in classes:
        name = _class_name(cls)
        assert str(cls.get("$schema", "")).startswith("https://json-schema.org/"), name
        assert cls.get("$id"), f"{name}: no $id"
        assert cls.get("x-aws-idp-document-type"), f"{name}: no x-aws-idp-document-type"
        assert cls.get("type") == "object", f"{name}: type is not object"
        assert cls.get("description"), f"{name}: no description"
        assert isinstance(cls.get("properties"), dict) and cls["properties"], (
            f"{name}: no properties"
        )


def test_every_class_names_required_fields_it_defines(
    classes: list[dict[str, Any]],
) -> None:
    for cls in classes:
        name = _class_name(cls)
        required = cls.get("required")
        assert isinstance(required, list) and required, f"{name}: no required fields"
        missing = sorted(set(required) - set(cls["properties"]))
        assert not missing, f"{name}: required fields not in properties: {missing}"


def test_the_review_confidence_threshold_is_set(config: dict[str, Any]) -> None:
    threshold = (config.get("hitl") or {}).get("confidence_threshold")
    assert threshold is not None, "set hitl.confidence_threshold in config/config.yaml"
    assert 0.0 < float(threshold) <= 1.0, (
        f"confidence_threshold {threshold} is not in (0, 1]"
    )


def _fields_without_description(node: Any, path: str) -> list[str]:
    """Every field under ``node`` (nested objects, list items, $defs) lacking one."""
    if not isinstance(node, dict):
        return []
    missing = []
    for name, prop in (node.get("properties") or {}).items():
        where = f"{path}.{name}"
        if not isinstance(prop, dict):
            continue
        # A field that is only a $ref takes its meaning from the definition.
        if "$ref" not in prop and not str(prop.get("description") or "").strip():
            missing.append(where)
        missing += _fields_without_description(prop, where)
        missing += _fields_without_description(prop.get("items"), f"{where}[]")
    for name, definition in (node.get("$defs") or {}).items():
        missing += _fields_without_description(definition, f"{path}.$defs.{name}")
    return missing


def test_every_extraction_field_has_a_description(
    classes: list[dict[str, Any]],
) -> None:
    # The description is the prompt for that field: without one, extraction has
    # only the field's name to go on.
    missing = [
        field
        for cls in classes
        for field in _fields_without_description(cls, _class_name(cls))
    ]
    assert not missing, f"fields with no description: {missing}"


def test_the_expected_fields_are_defined_and_required(
    classes: list[dict[str, Any]],
) -> None:
    if not EXPECTED_FIELDS.is_file():
        pytest.skip(f"{EXPECTED_FIELDS.name} is absent; nothing to compare")
    expected = yaml.safe_load(EXPECTED_FIELDS.read_text(encoding="utf-8")) or {}
    assert isinstance(expected, dict), f"{EXPECTED_FIELDS.name} is not a mapping"
    by_name = {_class_name(cls): cls for cls in classes}
    problems = []
    for class_name, fields in expected.items():
        cls = by_name.get(class_name)
        if cls is None:
            problems.append(f"{class_name}: no such class")
            continue
        for field in fields or []:
            if field not in (cls.get("properties") or {}):
                problems.append(f"{class_name}.{field}: not defined")
            elif field not in (cls.get("required") or []):
                problems.append(f"{class_name}.{field}: defined but not required")
    assert not problems, problems
