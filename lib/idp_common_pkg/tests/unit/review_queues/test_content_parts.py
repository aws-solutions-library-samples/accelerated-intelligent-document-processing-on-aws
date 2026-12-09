# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Content parts (CR-3, CR-4): building them from a caller's value, the types an item
takes, the size it keeps, and the drafts a person may edit."""

from typing import get_args

import pytest

from idp_common.review_queues.exceptions import ReviewValidationError
from idp_common.review_queues.parts import (
    MAX_CONTENT_BYTES,
    MAX_DRAFTS_BYTES,
    PART_ALIASES,
    PART_TYPES,
    PartAlias,
    check_drafts,
    content_json,
    content_parts,
    editable_drafts,
)

pytestmark = pytest.mark.unit

DECLARED = ["reason", "line_items", "draft"]
LETTER = {"name": "letter", "label": "Letter", "text": "Dear clinic", "editable": True}
PARTS = [
    {"type": "reason", "data": {"text": "Why"}},
    {"type": "draft", "data": LETTER},
    {"type": "draft", "data": {**LETTER, "name": "summary", "editable": False}},
]


def _code(call, *args) -> str:
    with pytest.raises(ReviewValidationError) as exc:
        call(*args)
    return exc.value.code


def test_a_list_keeps_its_order_and_drops_the_undeclared_types():
    parts, dropped = content_parts(
        [
            {"type": "line_items", "data": [{"amount": "1"}]},
            {"type": "reason", "text": "Why", "cite": {"section": "1"}},
            {"type": "policy_clause", "text": "x"},
            {"type": "chart", "data": {}},
        ],
        DECLARED,
    )
    # A part's fields beside its type are its data.
    assert parts == [
        {"type": "line_items", "data": [{"amount": "1"}]},
        {"type": "reason", "data": {"text": "Why", "cite": {"section": "1"}}},
    ]
    assert dropped == ["chart", "policy_clause"]
    assert content_parts(None, DECLARED) == ([], [])


def test_an_object_is_read_in_the_declared_order():
    parts, dropped = content_parts(
        {"draft": {"text": "d"}, "facts": {}, "reason": "r"}, DECLARED
    )
    assert parts == [
        {"type": "reason", "data": "r"},
        {"type": "draft", "data": {"text": "d"}},
    ]
    assert dropped == ["facts"]


def test_an_alias_names_its_type_in_the_value_and_in_the_declared_types():
    assert set(PART_ALIASES) == set(get_args(PartAlias))
    assert set(PART_ALIASES.values()) <= set(PART_TYPES)
    parts, dropped = content_parts(
        [
            {"type": "accumulators", "items": []},
            {"type": "citation", "text": "q"},
            {"type": "prior_cases", "items": []},
        ],
        ["totals", "policy_clause"],
    )
    assert [p["type"] for p in parts] == ["totals", "citation"]
    assert dropped == ["prior_cases"]
    parts, _ = content_parts(
        {"accumulators": {}, "citation": {}}, ["policy_clause", "totals"]
    )
    assert [p["type"] for p in parts] == ["citation", "totals"]


@pytest.mark.parametrize(
    "value", ["parts", 3, [{"data": {}}], [{"type": 3}], ["reason"]]
)
def test_a_value_that_is_not_parts_is_refused(value):
    assert _code(content_parts, value, DECLARED) == "BAD_ARGUMENT"


def test_content_over_200_kb_is_refused():
    under = [{"type": "reason", "data": "x" * (MAX_CONTENT_BYTES - 100)}]
    assert content_parts(under, DECLARED)[0] == under
    over = [{"type": "reason", "data": "é" * (MAX_CONTENT_BYTES // 2)}]
    assert _code(content_parts, over, DECLARED) == "CONTENT_TOO_LARGE"
    assert _code(content_json, over) == "CONTENT_TOO_LARGE"


@pytest.mark.parametrize(
    "parts",
    [
        [{"type": "chart", "data": {}}],
        [{"type": "policy_clause", "data": {}}],
        [{"type": "reason", "text": "beside its type"}],
        ["reason"],
    ],
)
def test_an_item_takes_only_known_types_as_type_and_data(parts):
    assert _code(content_json, parts) == "BAD_ARGUMENT"


def test_the_kept_content_is_compact_json():
    assert content_json(PARTS[:1]) == '[{"type":"reason","data":{"text":"Why"}}]'


def test_only_an_editable_draft_takes_an_edit():
    assert editable_drafts(PARTS) == {"letter"}
    assert check_drafts(PARTS, {"letter": "Dear Dr Lee"}) == {"letter": "Dear Dr Lee"}
    assert check_drafts([], {}) == {}
    for drafts in ({"summary": "x"}, {"nope": "x"}, {"letter": 3}, ["letter"]):
        assert _code(check_drafts, PARTS, drafts) == "BAD_ARGUMENT"


def test_drafts_over_64_kb_are_refused():
    edit = {"letter": "x" * (MAX_DRAFTS_BYTES - 20)}
    assert check_drafts(PARTS, edit) == edit
    assert _code(check_drafts, PARTS, {"letter": "x" * MAX_DRAFTS_BYTES}) == (
        "DRAFTS_TOO_LARGE"
    )
