"""Bounds on numeric text and nesting depth in the capacity validator."""

import json
from unittest.mock import patch

import pytest
import validation
from validation import (
    MAX_INPUT_DEPTH,
    MAX_NUMERIC_TEXT_LENGTH,
    ValidationError,
    validate_capacity_input,
)


def _nested(depth):
    value = 1
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.parametrize("flag", [True, False])
def test_a_boolean_is_not_a_number(flag):
    assert validation._finite_number(flag) is None


def test_numeric_text_longer_than_the_limit_is_not_a_number():
    assert validation._finite_number("1" * (MAX_NUMERIC_TEXT_LENGTH + 1)) is None


def test_whole_number_refuses_numeric_text_longer_than_the_limit():
    with pytest.raises(ValueError, match="too long"):
        validation._whole_number("9" * (MAX_NUMERIC_TEXT_LENGTH + 1))


def test_time_slots_text_that_parses_to_a_deep_list_is_refused():
    deep = json.dumps([_nested(MAX_INPUT_DEPTH + 2)])
    with pytest.raises(ValidationError, match="timeSlots nests deeper"):
        validate_capacity_input({"timeSlots": deep})


def test_time_slots_text_that_overflows_the_parser_is_refused():
    with patch.object(validation.json, "loads", side_effect=RecursionError):
        with pytest.raises(ValidationError, match="timeSlots nests deeper"):
            validate_capacity_input({"timeSlots": "[[[]]]"})


def test_user_config_nesting_too_deep_is_refused():
    deep = json.dumps({"a": _nested(MAX_INPUT_DEPTH + 2)})
    with pytest.raises(ValidationError, match="userConfig nests deeper"):
        validate_capacity_input({"userConfig": deep})


def test_user_config_text_that_overflows_the_parser_is_refused():
    with patch.object(validation.json, "loads", side_effect=RecursionError):
        with pytest.raises(ValidationError, match="userConfig nests deeper"):
            validate_capacity_input({"userConfig": '{"a": 1}'})


@pytest.mark.parametrize("absent", [None, ""])
def test_an_absent_numeric_field_normalizes_to_zero(absent):
    assert validation._as_number(absent) == 0
