# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline checks on config/config.yaml. None of them calls AWS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config" / "config.yaml"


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
