# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#2857: rows several shards each extracted for one record are not silently repeated.

The shard merge concatenated list rows in page order with no notion of row
identity. On a 27-page grant award form (six notices followed by a summary table
of all six), five-page shards gave 13 ``history`` rows instead of 6, two notices
three times each, with each record's values spread across its fragments, and the
section reported SUCCEEDED.

Decided design: a list may declare ``x-aws-idp-row-key`` naming the field that
identifies a row; rows with the same key are merged field by field (first
non-null wins, a differing value is a conflict), and their per-row confidence is
combined the same way. A list with no key keeps its rows, and likely duplicates
are reported as a processing issue.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from idp_common.extraction import runtime

pytestmark = pytest.mark.unit


class _Notice(BaseModel):
    award_number: str | None = None
    action_type: str | None = None
    total_approved: float | None = None
    budget: list[dict] | None = None


class _Grant(BaseModel):
    recipient: str | None = None
    history: list[_Notice] | None = None


def _model(keys: dict[str, tuple[str, ...]] | None) -> type[BaseModel]:
    # A fresh subclass per test, so a key attached in one test is not seen by
    # another.
    model = type("_GrantT", (_Grant,), {})
    if keys is not None:
        runtime.attach_row_keys(model, keys)
    return model


def _shard(model, history, page_start, recipient=None, assessment=None):
    data = model(recipient=recipient, history=history)
    response: dict[str, Any] = {
        "metering": {},
        "_shard_page_range": [page_start, page_start + 5],
    }
    if assessment is not None:
        response["_shard_assessment"] = {
            "assessment": assessment,
            "alerts": [],
            "page_start": page_start,
            "page_end": page_start + 5,
        }
    return data, response


def _grant_shards(model, with_assessment: bool = False):
    """Two detail shards and a summary shard, as in the measured document."""
    detail_1 = [
        {"award_number": "A-1", "budget": [{"line": "staff", "amount": 10}]},
        {"award_number": "A-2", "budget": [{"line": "travel", "amount": 5}]},
    ]
    detail_2 = [{"award_number": "A-3", "action_type": "New", "budget": []}]
    summary = [
        {"award_number": "A-1", "action_type": "New", "total_approved": 100.0},
        {"award_number": "a-2 ", "action_type": "Renewal", "total_approved": 50.0},
        {"award_number": "A-3", "action_type": "Supplement", "total_approved": 7.0},
    ]

    def _conf(rows):
        return [
            {k: {"confidence": 0.5 + i / 10} for k in row} for i, row in enumerate(rows)
        ]

    return [
        _shard(
            model,
            detail_1,
            0,
            recipient="Lab",
            assessment={"history": _conf(detail_1)} if with_assessment else None,
        ),
        _shard(
            model,
            detail_2,
            5,
            assessment={"history": _conf(detail_2)} if with_assessment else None,
        ),
        _shard(
            model,
            summary,
            10,
            assessment={"history": _conf(summary)} if with_assessment else None,
        ),
    ]


class TestRowKeysFromSchema:
    ROW = {
        "type": "object",
        "properties": {"award_number": {"type": "string"}, "year": {"type": "string"}},
    }

    def test_a_field_name_or_a_list(self):
        schema = {
            "properties": {
                "history": {
                    "type": "array",
                    "items": self.ROW,
                    "x-aws-idp-row-key": "award_number",
                },
                "budgets": {
                    "type": "array",
                    "items": self.ROW,
                    "x-aws-idp-row-key": ["award_number", "year"],
                },
                "plain": {"type": "array", "items": self.ROW},
            }
        }
        assert runtime.row_keys_from_schema(schema) == {
            "history": ("award_number",),
            "budgets": ("award_number", "year"),
        }

    def test_items_through_a_ref(self):
        schema = {
            "$defs": {"Notice": self.ROW},
            "properties": {
                "history": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/Notice"},
                    "x-aws-idp-row-key": "award_number",
                }
            },
        }
        assert runtime.row_keys_from_schema(schema) == {"history": ("award_number",)}

    def test_a_field_the_rows_do_not_declare_is_ignored(self):
        schema = {
            "properties": {
                "history": {
                    "type": "array",
                    "items": self.ROW,
                    "x-aws-idp-row-key": "award_no",
                }
            }
        }
        assert runtime.row_keys_from_schema(schema) == {}


class TestKeyedMerge:
    def test_rows_with_the_same_key_become_one_row(self):
        model = _model({"history": ("award_number",)})
        merged, metering, conflicts = runtime._merge_shard_results(
            _grant_shards(model), model
        )
        history = merged["history"]
        assert [r["award_number"] for r in history] == ["A-1", "A-2", "A-3"]
        # Values that were spread across fragments are combined into one row.
        assert history[0]["action_type"] == "New"
        assert history[0]["total_approved"] == 100.0
        assert history[0]["budget"] == [{"line": "staff", "amount": 10}]
        assert history[1]["action_type"] == "Renewal"  # "a-2 " matched "A-2"
        record = metering["_shard_merged_rows"]
        assert [(m["key"]["award_number"], m["rows_merged"]) for m in record] == [
            ("A-1", 2),
            ("A-2", 2),
            ("A-3", 2),
        ]
        assert record[0]["shards"] == [0, 2]
        # The detail shard said "New" for A-3, the summary "Supplement": the first
        # is kept and the difference is recorded, under the row's key.
        assert {(c["field"], c["kept"], c["discarded"]) for c in conflicts} == {
            ("history[award_number=A-3].action_type", "New", "Supplement")
        }
        assert "_shard_suspected_duplicate_rows" not in metering

    def test_rows_with_an_empty_key_are_never_merged(self):
        model = _model({"history": ("award_number",)})
        shards = [
            _shard(model, [{"award_number": None, "action_type": "New"}], 0),
            _shard(model, [{"award_number": None, "action_type": "New"}], 5),
        ]
        merged, metering, _ = runtime._merge_shard_results(shards, model)
        assert len(merged["history"]) == 2
        assert "_shard_merged_rows" not in metering

    def test_the_section_result_validates(self):
        model = _model({"history": ("award_number",)})
        merged, _, _ = runtime._merge_shard_results(_grant_shards(model), model)
        assert len(model(**merged).history) == 3


class TestUnkeyedDetection:
    def test_rows_are_kept_and_likely_duplicates_reported(self):
        model = _model(None)
        shards = [
            _shard(model, [{"award_number": "A-1", "action_type": "New"}], 0),
            _shard(
                model,
                [
                    {
                        "award_number": "A-1",
                        "action_type": "New",
                        "total_approved": 1.0,
                    },
                    {"award_number": "A-9", "action_type": "New"},
                ],
                5,
            ),
        ]
        merged, metering, _ = runtime._merge_shard_results(shards, model)
        assert len(merged["history"]) == 3  # data unchanged
        suspected = metering["_shard_suspected_duplicate_rows"]
        assert suspected == [
            {"field": "history", "pairs": 1, "rows": [0, 1], "examples": [[0, 1]]}
        ]

    def test_rows_from_one_shard_are_not_compared(self):
        model = _model(None)
        rows = [{"award_number": "A-1", "action_type": "New"}] * 2
        shards = [_shard(model, rows, 0), _shard(model, [], 5)]
        _, metering, _ = runtime._merge_shard_results(shards, model)
        assert "_shard_suspected_duplicate_rows" not in metering

    def test_rows_that_differ_are_not_reported(self):
        model = _model(None)
        shards = [
            _shard(model, [{"award_number": "A-1", "action_type": "New"}], 0),
            _shard(model, [{"award_number": "A-1", "action_type": "Renewal"}], 5),
        ]
        _, metering, _ = runtime._merge_shard_results(shards, model)
        assert "_shard_suspected_duplicate_rows" not in metering

    def test_one_shared_value_is_not_enough(self):
        model = _model(None)
        shards = [
            _shard(model, [{"award_number": "A-1", "action_type": "New"}], 0),
            _shard(model, [{"award_number": "A-1", "total_approved": 2.0}], 5),
        ]
        _, metering, _ = runtime._merge_shard_results(shards, model)
        assert "_shard_suspected_duplicate_rows" not in metering


class TestConfidenceFollowsTheMergedRows:
    def test_one_confidence_row_per_merged_row_from_the_kept_values(self):
        model = _model({"history": ("award_number",)})
        shards = _grant_shards(model, with_assessment=True)
        merged, _, _ = runtime._merge_shard_results(shards, model)
        collated = runtime.collate_shard_assessments(shards, model)
        assert collated is not None
        assessment, _alerts = collated
        history = assessment["history"]
        assert len(history) == len(merged["history"]) == 3
        # A-1: award_number and budget from the first shard's row 0 (0.5),
        # action_type and total_approved from the summary's row 0 (0.5 there too,
        # so use A-2 to tell them apart).
        a2 = history[1]
        assert a2["award_number"]["confidence"] == 0.6  # detail row 1
        assert a2["action_type"]["confidence"] == 0.6  # summary row 1
        a3 = history[2]
        assert a3["action_type"]["confidence"] == 0.5  # kept "New", detail row 0
        assert a3["total_approved"]["confidence"] == 0.7  # summary row 2

    def test_a_misaligned_keyed_list_is_left_to_the_assessment_step(self):
        model = _model({"history": ("award_number",)})
        shards = _grant_shards(model, with_assessment=True)
        # The last shard's confidence is one row short: its rows cannot be
        # combined with the right confidence.
        shards[2][1]["_shard_assessment"]["assessment"]["history"].pop()
        assert runtime.collate_shard_assessments(shards, model) is None

    def test_an_unkeyed_list_collates_as_before(self):
        model = _model(None)
        shards = _grant_shards(model, with_assessment=True)
        assessment, _ = runtime.collate_shard_assessments(shards, model)
        assert len(assessment["history"]) == 6


class TestTheServiceWiring:
    SCHEMA = {
        "$id": "Grant",
        "type": "object",
        "x-aws-idp-document-type": "Grant",
        "properties": {
            "history": {
                "type": "array",
                "x-aws-idp-row-key": "award_number",
                "items": {
                    "type": "object",
                    "properties": {
                        "award_number": {"type": "string"},
                        "action_type": {"type": "string"},
                    },
                },
            }
        },
    }

    def test_the_shard_model_carries_the_row_keys(self):
        from idp_common.config.models import IDPConfig
        from idp_common.extraction.service import ExtractionService

        svc = ExtractionService(config=IDPConfig())
        model = svc._shard_transport_model(self.SCHEMA, "Grant")
        assert runtime._row_keys_of(model) == {"history": ("award_number",)}

    def test_the_section_reports_suspected_duplicates(self):
        from idp_common.config.models import IDPConfig
        from idp_common.extraction.service import ExtractionService

        svc = ExtractionService(
            config=IDPConfig(**{"extraction": {"mode": "advanced"}})
        )
        svc._reset_context()
        svc._class_schema = self.SCHEMA
        issues = svc._build_extraction_issues(
            extracted_fields={"history": [{"award_number": "A"}] * 2},
            metadata={
                "shard_suspected_duplicate_rows": [
                    {"field": "history", "pairs": 1, "rows": [0, 1], "examples": []}
                ]
            },
            section_id="1",
        )
        issue = next(
            i
            for i in issues
            if i.code == ExtractionService.SUSPECTED_DUPLICATE_ROWS_CODE
        )
        assert issue.severity == "warning"
        assert "x-aws-idp-row-key" in issue.message
        assert issue.details["fields"] == ["history"]

    def test_the_config_accepts_a_valid_key_and_rejects_an_unknown_field(self):
        import copy

        from idp_common.config.models import IDPConfig

        IDPConfig(classes=[self.SCHEMA])
        bad = copy.deepcopy(self.SCHEMA)
        bad["properties"]["history"]["x-aws-idp-row-key"] = "award_no"
        with pytest.raises(ValueError, match="award_no"):
            IDPConfig(classes=[bad])
        scalar = copy.deepcopy(self.SCHEMA)
        scalar["properties"]["title"] = {"type": "string", "x-aws-idp-row-key": "x"}
        with pytest.raises(ValueError, match="not an array"):
            IDPConfig(classes=[scalar])


def test_the_config_checks_a_key_declared_through_a_ref():
    from idp_common.config.models import IDPConfig

    schema = {
        "$id": "Grant",
        "type": "object",
        "x-aws-idp-document-type": "Grant",
        "$defs": {
            "History": {
                "type": "array",
                "x-aws-idp-row-key": "award_no",
                "items": {
                    "type": "object",
                    "properties": {"award_number": {"type": "string"}},
                },
            }
        },
        "properties": {"history": {"$ref": "#/$defs/History"}},
    }
    with pytest.raises(ValueError, match="award_no"):
        IDPConfig(classes=[schema])
    schema["$defs"]["History"]["x-aws-idp-row-key"] = "award_number"
    IDPConfig(classes=[schema])
    assert runtime.row_keys_from_schema(schema) == {"history": ("award_number",)}


@pytest.mark.parametrize(
    "where",
    ["nested_property", "unreferenced_def", "nested_in_def"],
)
def test_a_row_key_the_merge_would_ignore_is_refused(where):
    """The merge reads a row key only on a top-level list (or the $defs entry one
    references directly). Anywhere else it would be ignored silently."""
    from idp_common.config.models import IDPConfig

    row = {
        "type": "object",
        "properties": {
            "award_number": {"type": "string"},
            "budget": {
                "type": "array",
                "items": {"type": "object", "properties": {"line": {"type": "string"}}},
            },
        },
    }
    schema: dict = {
        "$id": "Grant",
        "type": "object",
        "x-aws-idp-document-type": "Grant",
        "properties": {"history": {"type": "array", "items": row}},
    }
    if where == "nested_property":
        row["properties"]["budget"]["x-aws-idp-row-key"] = "line"
    elif where == "unreferenced_def":
        schema["$defs"] = {
            "Other": {"type": "array", "x-aws-idp-row-key": "line", "items": row}
        }
    else:
        nested = {"type": "array", "items": row, "x-aws-idp-row-key": "award_number"}
        schema["$defs"] = {"Wrapper": {"type": "object", "properties": {"x": nested}}}
    with pytest.raises(ValueError, match="nested list would be ignored"):
        IDPConfig(classes=[schema])


def test_a_row_key_on_a_multi_instance_class_is_refused_and_ignored(caplog):
    """x-aws-idp-multi-instance wraps the class in instances[], so its lists are
    no longer top-level and the merge would not read the key."""
    import copy

    from idp_common.config.models import IDPConfig
    from idp_common.schema.multi_instance import wrap_class_schema

    schema = copy.deepcopy(TestTheServiceWiring.SCHEMA)
    schema["x-aws-idp-multi-instance"] = True
    with pytest.raises(ValueError, match="multi-instance"):
        IDPConfig(classes=[schema])
    with caplog.at_level("WARNING"):
        assert runtime.row_keys_from_schema(wrap_class_schema(schema)) == {}
    assert "ignored on a multi-instance class" in caplog.text


def test_a_key_one_shard_returned_twice_is_not_merged():
    """Two rows one shard returned with the same key may be two real records the
    key does not tell apart (two payments against one award), so that key's rows
    are kept as they are; keys from different shards still merge."""
    model = _model({"history": ("award_number",)})
    shards = [
        _shard(
            model,
            [
                {"award_number": "A-1", "total_approved": 10.0},
                {"award_number": "A-1", "total_approved": 20.0},
                {"award_number": "A-2", "action_type": "New"},
            ],
            0,
        ),
        _shard(
            model,
            [
                {"award_number": "A-1", "action_type": "New"},
                {"award_number": "A-2", "total_approved": 5.0},
            ],
            5,
        ),
    ]
    merged, metering, conflicts = runtime._merge_shard_results(shards, model)
    history = merged["history"]
    assert [r["award_number"] for r in history] == ["A-1", "A-1", "A-2", "A-1"]
    assert [r["total_approved"] for r in history if r["award_number"] == "A-1"] == [
        10.0,
        20.0,
        None,
    ]
    a2 = next(r for r in history if r["award_number"] == "A-2")
    assert a2["action_type"] == "New" and a2["total_approved"] == 5.0
    assert [m["key"]["award_number"] for m in metering["_shard_merged_rows"]] == ["A-2"]
    assert conflicts == []


def test_a_row_key_on_a_class_that_is_not_a_document_type_is_refused():
    """Such a class is never extracted as a section, so the merge never reads the
    key; the schema editor refuses it too, so the two agree."""
    import copy

    from idp_common.config.models import IDPConfig

    shared = copy.deepcopy(TestTheServiceWiring.SCHEMA)
    shared["$id"] = "Notice"
    shared["x-aws-idp-document-type"] = False
    with pytest.raises(ValueError, match="not a document class"):
        IDPConfig(classes=[shared])
