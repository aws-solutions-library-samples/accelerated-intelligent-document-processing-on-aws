# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Advanced-mode shard merge keeps every value a shard extracted.

Three defects, one merge (``idp_common.extraction.runtime``):

* #2800 — a list row with three or more fields and fewer than two values was
  dropped as a phantom wherever it sat, so a shard that read only the dates of a
  daily table lost every row. A phantom is now only a trailing row that continues
  a row counter after a dense row of the same shard, and each drop is recorded.
* #2803 — a nested object was merged as one value, so a first shard's empty
  skeleton beat a later shard's real values. Objects now merge leaf by leaf.
* #2801 — the processing report labelled every sharded section "single agent",
  because ``_shard_process_trace`` was read and never written. The merge writes it.

The shard shapes are the ones in the issues.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from idp_common.config.models import IDPConfig
from idp_common.extraction.runtime import (
    InProcessRuntime,
    _accumulate_metering,
    _merge_value,
    _phantom_row_indices,
    _prune_phantom_rows_from_assessment,
    collate_shard_assessments,
    extract_one_shard,
    merge_assessment_dicts,
    merge_shard_dicts,
    merge_shard_results,
)
from idp_common.extraction.service import (
    ExtractionResult,
    ExtractionService,
    SectionInfo,
)
from idp_common.models import Document, Section, Status

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------- #
# Models shaped like the issues' fixtures
# --------------------------------------------------------------------------- #
class Day(BaseModel):
    report_date: str | None = None
    footage_drilled: float | None = None
    rotating_hours: float | None = None
    mud_weight: float | None = None


class DrillingReport(BaseModel):
    well_name: str | None = None
    days: list[Day] | None = None


class BHA(BaseModel):
    vibration_feet: float | None = None


class Assemblies(BaseModel):
    bha_1: BHA | None = None
    bha_2: BHA | None = None


class Doc(BaseModel):
    assemblies: Assemblies | None = None
    total: float | None = None


class Casing(BaseModel):
    size: str | None = None
    depth: float | None = None


class WellInfo(BaseModel):
    operator: str | None = None
    casings: list[Casing] | None = None


class WellDoc(BaseModel):
    well: WellInfo | None = None


class Txn(BaseModel):
    RowID: int | None = None
    Symbol: str | None = None
    Account: str | None = None
    Qty: str | None = None


class Ledger(BaseModel):
    transactions: list[Txn] | None = None


def _dates(n: int, start: int = 1) -> list[Day]:
    return [Day(report_date=f"2024-03-{d:02d}") for d in range(start, start + n)]


def _resp(page_start: int | None = None, page_end: int | None = None) -> dict:
    response: dict = {"metering": {}}
    if page_start is not None:
        response["_shard_page_range"] = [page_start, page_end]
    return response


# --------------------------------------------------------------------------- #
# #2800 — real one-value rows survive
# --------------------------------------------------------------------------- #
class TestRealSparseRowsSurvive:
    def test_the_issue_shape_keeps_all_six_dates(self):
        """drilling_report_bundle_01: 4 shards, two of them returned 5 and 1 rows
        of ``days``, each with the date read and the three measurements null."""
        shards = [
            (DrillingReport(well_name="Unit 7", days=[]), _resp(0, 3)),
            (DrillingReport(days=_dates(5)), _resp(4, 7)),
            (DrillingReport(days=None), _resp(8, 11)),
            (DrillingReport(days=_dates(1, start=6)), _resp(12, 15)),
        ]
        merged, metering, conflicts = merge_shard_results(shards, DrillingReport)
        assert [d["report_date"] for d in merged["days"]] == [
            f"2024-03-{d:02d}" for d in range(1, 7)
        ]
        assert "_shard_dropped_rows" not in metering
        assert conflicts == []

    def test_a_list_of_one_sparse_row_is_kept(self):
        merged, metering, _ = merge_shard_results(
            [(DrillingReport(days=_dates(1)), _resp())], DrillingReport
        )
        assert merged["days"] == [Day(report_date="2024-03-01").model_dump()]
        assert "_shard_dropped_rows" not in metering

    def test_a_list_of_one_row_holding_only_a_row_id_is_kept(self):
        """The bound of the rule, stated: with no dense row before it in its own
        shard there is no table for the row to continue, and a one-value row
        cannot be told apart from a real one, so it is kept."""
        merged, _, _ = merge_shard_results(
            [
                (Ledger(transactions=[Txn(RowID=1, Symbol="A", Account="X")]), {}),
                (Ledger(transactions=[Txn(RowID=2)]), {}),
            ],
            Ledger,
        )
        assert [t["RowID"] for t in merged["transactions"]] == [1, 2]

    def test_a_sparse_row_mid_list_is_kept(self):
        rows = [
            Txn(RowID=1, Symbol="A", Account="X", Qty="5"),
            Txn(RowID=2),
            Txn(RowID=3, Symbol="B", Account="Y", Qty="9"),
        ]
        merged, metering, _ = merge_shard_results(
            [(Ledger(transactions=rows), {})], Ledger
        )
        assert [t["RowID"] for t in merged["transactions"]] == [1, 2, 3]
        assert "_shard_dropped_rows" not in metering

    def test_a_trailing_one_value_row_that_is_not_a_counter_is_kept(self):
        """A last day whose measurements were illegible, after full days."""
        days = [
            Day(report_date="2024-03-01", footage_drilled=310, rotating_hours=11),
            Day(report_date="2024-03-02"),
        ]
        merged, _, _ = merge_shard_results(
            [(DrillingReport(days=days), {})], DrillingReport
        )
        assert len(merged["days"]) == 2

    def test_a_trailing_row_id_continuation_is_dropped_and_recorded(self):
        rows = [
            Txn(RowID=1, Symbol="A", Account="X", Qty="5"),
            Txn(RowID=2, Symbol="B", Account="Y", Qty="7"),
            Txn(RowID=3),
            Txn(RowID=4),
        ]
        merged, metering, _ = merge_shard_results(
            [(Ledger(transactions=rows), _resp(10, 14))], Ledger
        )
        assert [t["RowID"] for t in merged["transactions"]] == [1, 2]
        assert metering["_shard_dropped_rows"] == [
            {
                "field": "transactions",
                "shard": 0,
                "page_start": 10,
                "page_end": 14,
                "count": 2,
                "rows": [
                    {"RowID": 3, "Symbol": None, "Account": None, "Qty": None},
                    {"RowID": 4, "Symbol": None, "Account": None, "Qty": None},
                ],
            }
        ]

    def test_the_drop_log_carries_no_row_values(self, caplog):
        """The rows are document content: the metadata keeps them, the log not."""
        rows = [
            Txn(RowID=1, Symbol="SECRETSYM", Account="ACCT-998877", Qty="5"),
            Txn(RowID=2),
        ]
        with caplog.at_level("INFO", logger="idp_common.extraction.runtime"):
            _merged, metering, _ = merge_shard_results(
                [(Ledger(transactions=rows), {})], Ledger
            )
        assert metering["_shard_dropped_rows"][0]["rows"] == [rows[1].model_dump()]
        logged = [r.getMessage() for r in caplog.records if "phantom" in r.getMessage()]
        assert logged, "the drop must still be logged"
        assert all("'rows'" not in m and "RowID" not in m for m in logged)

    def test_a_trailing_all_null_row_after_a_dense_row_is_dropped(self):
        rows = [Txn(RowID=1, Symbol="A", Account="X"), Txn()]
        merged, _, _ = merge_shard_results([(Ledger(transactions=rows), {})], Ledger)
        assert len(merged["transactions"]) == 1

    def test_the_tail_stops_at_the_first_row_that_is_not_a_continuation(self):
        """Row 3 breaks the count (a gap), so it and everything after it stay."""
        rows = [
            {"RowID": 1, "Symbol": "A", "Account": "X", "Qty": "5"},
            {"RowID": 2, "Symbol": None, "Account": None, "Qty": None},
            {"RowID": 9, "Symbol": None, "Account": None, "Qty": None},
            {"RowID": 10, "Symbol": None, "Account": None, "Qty": None},
        ]
        assert _phantom_row_indices(rows) == [1]

    def test_string_row_ids_count_as_a_counter(self):
        rows = [
            {"No": "7", "Desc": "x", "Amt": "1"},
            {"No": "8", "Desc": None, "Amt": None},
        ]
        assert _phantom_row_indices(rows) == [1]

    @pytest.mark.parametrize(
        "rows",
        [
            [],
            [{"a": 1, "b": None, "c": None}],
            [{"a": 1, "b": None, "c": None}, {"a": 2, "b": None, "c": None}],
            ["x", "y"],
            [{"a": 1, "b": 2}, {"a": 2, "b": None}],  # 2-field rows: never sparse
            [{"a": True, "b": 1, "c": 1}, {"a": True, "b": None, "c": None}],
        ],
    )
    def test_nothing_is_a_phantom_without_a_counter_after_a_dense_row(self, rows):
        assert _phantom_row_indices(rows) == []

    def test_the_assessment_is_pruned_in_lockstep_with_the_data(self):
        real1 = {"RowID": 1, "Symbol": "A", "Account": "X", "Qty": "5"}
        sparse = {"RowID": 5, "Symbol": None, "Account": None, "Qty": None}
        real2 = {"RowID": 6, "Symbol": "B", "Account": "Y", "Qty": "9"}
        phantom = {"RowID": 7, "Symbol": None, "Account": None, "Qty": None}
        extracted = {"transactions": [real1, sparse, real2, phantom]}
        assessment = {"transactions": [{"c": 0.1}, {"c": 0.2}, {"c": 0.3}, {"c": 0.4}]}
        _prune_phantom_rows_from_assessment(extracted, assessment)
        # The mid-list sparse row is real and keeps its score; the phantom goes.
        assert [a["c"] for a in assessment["transactions"]] == [0.1, 0.2, 0.3]
        merged, _, _ = merge_shard_results(
            [(Ledger(transactions=[Txn(**r) for r in extracted["transactions"]]), {})],
            Ledger,
        )
        assert len(merged["transactions"]) == len(assessment["transactions"])


# --------------------------------------------------------------------------- #
# #2803 — nested objects merge leaf by leaf
# --------------------------------------------------------------------------- #
class TestNestedObjectsMergeLeafByLeaf:
    def test_the_issue_shape_keeps_the_later_shards_values(self):
        s1 = Doc(assemblies=Assemblies(bha_1=BHA(), bha_2=BHA()))  # keys, no values
        s2 = Doc(
            assemblies=Assemblies(
                bha_1=BHA(vibration_feet=350), bha_2=BHA(vibration_feet=70)
            ),
            total=430,
        )
        merged, _, conflicts = merge_shard_results([(s1, {}), (s2, {})], Doc)
        assert merged == {
            "assemblies": {
                "bha_1": {"vibration_feet": 350},
                "bha_2": {"vibration_feet": 70},
            },
            "total": 430,
        }
        assert conflicts == []

    def test_leaves_can_come_from_different_shards(self):
        s1 = Doc(assemblies=Assemblies(bha_1=BHA(vibration_feet=350), bha_2=BHA()))
        s2 = Doc(assemblies=Assemblies(bha_1=BHA(), bha_2=BHA(vibration_feet=70)))
        merged, _, conflicts = merge_shard_results([(s1, {}), (s2, {})], Doc)
        assert merged["assemblies"] == {
            "bha_1": {"vibration_feet": 350},
            "bha_2": {"vibration_feet": 70},
        }
        assert conflicts == []

    @pytest.mark.parametrize(
        "first, second",
        [
            (Doc(assemblies=Assemblies(bha_1=BHA(), bha_2=BHA())), Doc()),
            (Doc(), Doc(assemblies=Assemblies(bha_1=BHA(), bha_2=BHA()))),
            (
                Doc(assemblies=Assemblies(bha_1=BHA(), bha_2=BHA())),
                Doc(assemblies=Assemblies(bha_1=BHA(), bha_2=BHA())),
            ),
        ],
    )
    def test_an_all_null_object_merges_to_its_skeleton(self, first, second):
        merged, _, conflicts = merge_shard_results([(first, {}), (second, {})], Doc)
        assert merged["assemblies"] == {
            "bha_1": {"vibration_feet": None},
            "bha_2": {"vibration_feet": None},
        }
        assert conflicts == []

    def test_an_object_no_shard_returned_stays_null(self):
        merged, _, _ = merge_shard_results([(Doc(), {}), (Doc(), {})], Doc)
        assert merged == {"assemblies": None, "total": None}

    def test_conflicting_leaves_keep_the_earlier_pages_value(self):
        """The earlier shard covers the earlier pages, where a section normally
        states its value of record; the later value is recorded, not lost."""
        s1 = Doc(assemblies=Assemblies(bha_1=BHA(vibration_feet=350)))
        s2 = Doc(assemblies=Assemblies(bha_1=BHA(vibration_feet=355)))
        merged, _, conflicts = merge_shard_results([(s1, {}), (s2, {})], Doc)
        assert merged["assemblies"]["bha_1"]["vibration_feet"] == 350
        assert conflicts == [
            {
                "field": "assemblies.bha_1.vibration_feet",
                "kept": 350,
                "discarded": 355,
            }
        ]

    def test_the_step_functions_path_orders_by_page_before_choosing(self):
        shard_dicts = [
            {
                "extracted_fields": {"assemblies": {"bha_1": {"vibration_feet": 355}}},
                "page_start": 5,
                "page_end": 9,
            },
            {
                "extracted_fields": {"assemblies": {"bha_1": {"vibration_feet": 350}}},
                "page_start": 0,
                "page_end": 4,
            },
        ]
        merged, _, conflicts = merge_shard_dicts(shard_dicts, Doc)
        assert merged["assemblies"]["bha_1"]["vibration_feet"] == 350
        assert conflicts[0]["discarded"] == 355

    def test_nested_lists_concatenate_in_page_order(self):
        s1 = WellDoc(
            well=WellInfo(operator="Acme", casings=[Casing(size="13 3/8", depth=500)])
        )
        s2 = WellDoc(well=WellInfo(casings=[Casing(size="9 5/8", depth=4200)]))
        s3 = WellDoc(well=WellInfo(casings=None))
        merged, _, conflicts = merge_shard_results(
            [(s1, {}), (s2, {}), (s3, {})], WellDoc
        )
        assert merged["well"]["operator"] == "Acme"
        assert [c["size"] for c in merged["well"]["casings"]] == ["13 3/8", "9 5/8"]
        assert conflicts == []

    def test_the_merge_does_not_alias_the_incoming_value(self):
        incoming = {"casings": [{"size": "a"}], "operator": {"name": "Acme"}}
        first = _merge_value(None, incoming, "well", [])
        merged = _merge_value(first, {"casings": [{"size": "b"}]}, "well", [])
        merged["casings"][0]["size"] = "changed"
        merged["operator"]["name"] = "changed"
        assert incoming == {"casings": [{"size": "a"}], "operator": {"name": "Acme"}}

    def test_an_all_sparse_list_is_left_whole_even_with_a_counter(self):
        rows = [
            {"RowID": 1, "Symbol": None, "Account": None},
            {"RowID": 2, "Symbol": None, "Account": None},
        ]
        assert _phantom_row_indices(rows) == []

    def test_the_assessment_follows_the_shard_whose_value_was_kept(self):
        """Collated with the data, a leaf's confidence comes from the shard the
        merged value came from, not from the first shard that assessed the
        object (which returned a null there)."""
        null_leaf = {"confidence": 0.05}
        s1 = Doc(assemblies=Assemblies(bha_1=BHA(), bha_2=BHA()))
        s2 = Doc(
            assemblies=Assemblies(
                bha_1=BHA(vibration_feet=350), bha_2=BHA(vibration_feet=70)
            ),
            total=430,
        )
        a1 = {
            "assemblies": {
                "bha_1": {"vibration_feet": null_leaf},
                "bha_2": {"vibration_feet": null_leaf},
            },
            "total": null_leaf,
        }
        a2 = {
            "assemblies": {
                "bha_1": {"vibration_feet": {"confidence": 0.9}},
                "bha_2": {"vibration_feet": {"confidence": 0.8}},
            },
            "total": {"confidence": 0.7},
        }
        results = [
            (s1, {"_shard_assessment": {"assessment": a1, "page_start": 0}}),
            (s2, {"_shard_assessment": {"assessment": a2, "page_start": 4}}),
        ]
        collated = collate_shard_assessments(results, Doc)
        assert collated is not None
        merged, _ = collated
        assert merged["assemblies"]["bha_1"]["vibration_feet"]["confidence"] == 0.9
        assert merged["assemblies"]["bha_2"]["vibration_feet"]["confidence"] == 0.8
        assert merged["total"]["confidence"] == 0.7

    def test_a_conflicting_leaf_keeps_the_kept_values_assessment(self):
        a1 = {"total": {"confidence": 0.6}}
        a2 = {"total": {"confidence": 0.99}}
        merged, _ = merge_assessment_dicts(
            [{"assessment": a1}, {"assessment": a2}],
            set(),
            shard_data=[{"total": 1}, {"total": 2}],
        )
        assert merged["total"]["confidence"] == 0.6

    def test_an_unassessed_shard_holding_the_value_drops_the_null_score(self):
        """Shard 2 holds the value but assessed nothing: the confidence shard 1
        gave its null must not be attached to shard 2's value."""
        results = [
            (
                Doc(total=None),
                {
                    "_shard_assessment": {
                        "assessment": {"total": {"confidence": 0.05}},
                        "page_start": 0,
                    }
                },
            ),
            (Doc(total=430), _resp(4, 7)),
        ]
        collated = collate_shard_assessments(results, Doc)
        assert collated is not None
        assert "total" not in collated[0]

    def test_without_data_the_first_assessment_still_wins(self):
        merged, _ = merge_assessment_dicts(
            [{"assessment": {"x": {"c": 1}}}, {"assessment": {"x": {"c": 2}}}], set()
        )
        assert merged["x"] == {"c": 1}

    def test_nested_list_assessments_concatenate_when_aligned(self):
        data = [
            {"well": {"casings": [{"size": "a"}]}},
            {"well": {"casings": [{"size": "b"}, {"size": "c"}]}},
        ]
        assessments = [
            {"assessment": {"well": {"casings": [{"size": {"c": 1}}]}}},
            {
                "assessment": {
                    "well": {"casings": [{"size": {"c": 2}}, {"size": {"c": 3}}]}
                }
            },
        ]
        merged, _ = merge_assessment_dicts(assessments, set(), shard_data=data)
        assert [r["size"]["c"] for r in merged["well"]["casings"]] == [1, 2, 3]

    def test_a_misaligned_nested_list_assessment_keeps_the_aligned_prefix(self):
        data = [
            {"well": {"casings": [{"size": "a"}]}},
            {"well": {"casings": [{"size": "b"}, {"size": "c"}]}},
        ]
        assessments = [
            {"assessment": {"well": {"casings": [{"size": {"c": 1}}]}}},
            {"assessment": {"well": {"casings": [{"size": {"c": 2}}]}}},
        ]
        merged, _ = merge_assessment_dicts(assessments, set(), shard_data=data)
        assert [r["size"]["c"] for r in merged["well"]["casings"]] == [1]


# --------------------------------------------------------------------------- #
# #2801 — the shard trace is written, and the report reads it
# --------------------------------------------------------------------------- #
def _payload(start: int, end: int) -> dict:
    return {
        "content": [{"text": f"pages {start}-{end}"}],
        "page_start": start,
        "page_end": end,
        "total_pages": 16,
    }


def _runner(per_shard: dict[int, DrillingReport]):
    async def runner(*, shard_index, total_shards, payload, **kwargs):
        return per_shard[payload["page_start"]], {
            "metering": {"Extraction/bedrock/m": {"inputTokens": 1}}
        }

    return runner


def _run_in_process(pages: list[tuple[int, int]]) -> dict:
    per_shard = {start: DrillingReport(days=_dates(1, start + 1)) for start, _ in pages}
    _merged, response = asyncio.run(
        InProcessRuntime(max_parallelism=3).run(
            shard_payloads=[_payload(s, e) for s, e in pages],
            model_id="m",
            data_format=DrillingReport,
            config=IDPConfig(),
            section_id="sec",
            shard_runner=_runner(per_shard),
        )
    )
    return response["metering"]


PAGES = [(0, 3), (4, 7), (8, 11), (12, 15)]


class TestTheShardTraceIsWritten:
    def test_the_in_process_runtime_writes_count_pages_and_parallelism(self):
        metering = _run_in_process(PAGES)
        assert metering["_shard_process_trace"] == {
            "num_shards": 4,
            "page_ranges": [{"page_start": s, "page_end": e} for s, e in PAGES],
            "runtime": "in_process",
            "max_parallelism": 3,
        }

    def test_the_step_functions_merge_writes_count_and_pages(self):
        shard_dicts = [
            {"extracted_fields": {"days": []}, "page_start": s, "page_end": e}
            for s, e in reversed(PAGES)
        ]
        _m, metering, _c = merge_shard_dicts(shard_dicts, DrillingReport)
        trace = metering["_shard_process_trace"]
        assert trace["num_shards"] == 4
        assert trace["page_ranges"] == [
            {"page_start": s, "page_end": e} for s, e in PAGES
        ]

    def test_accumulating_metering_never_sums_the_markers(self):
        target = {"_shard_process_trace": {"num_shards": 4}}
        _accumulate_metering(
            target,
            {
                "_shard_process_trace": {"num_shards": 9},
                "_shard_dropped_rows": [{"field": "x", "count": 1}],
            },
        )
        assert target["_shard_process_trace"] == {"num_shards": 4}
        assert target["_shard_dropped_rows"] == [{"field": "x", "count": 1}]


SCHEMA = {
    "type": "object",
    "properties": {
        "well_name": {"type": "string"},
        "days": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "report_date": {"type": "string"},
                    "footage_drilled": {"type": "number"},
                    "rotating_hours": {"type": "number"},
                    "mud_weight": {"type": "number"},
                },
            },
        },
    },
}


def _save(metering: dict) -> tuple[dict, ExtractionResult]:
    cfg = IDPConfig(
        **{"extraction": {"mode": "advanced", "agentic": {"enabled": True}}}
    )
    svc = ExtractionService(config=cfg)
    svc._reset_context()
    svc._class_schema = SCHEMA
    doc = Document(
        id="d",
        input_key="d.pdf",
        input_bucket="in",
        output_bucket="out",
        status=Status.EXTRACTING,
    )
    section = Section(section_id="1", classification="Report", page_ids=["1"])
    doc.sections = [section]
    info = SectionInfo(
        class_label="Report",
        sorted_page_ids=["1"],
        page_indices=[0],
        output_bucket="out",
        output_key="d.pdf/sections/1/result.json",
        output_uri="s3://out/d.pdf/sections/1/result.json",
        start_page=1,
        end_page=16,
    )
    result = ExtractionResult(
        extracted_fields={"well_name": None, "days": [{"report_date": "2024-03-01"}]},
        metering=metering,
        parsing_succeeded=True,
        total_duration=1.0,
    )
    with patch("idp_common.extraction.service.s3.write_content") as write:
        svc._save_results(doc, section, result, info, "1", 0.0)
    written = write.call_args.args[0]
    return written["metadata"], result


class TestTheReportShowsTheShards:
    def test_a_sharded_run_is_reported_with_its_shard_count(self):
        """The trace comes from a real sharded run, not a hand-built dict."""
        metadata, _ = _save(_run_in_process(PAGES))
        assert metadata["shard_trace"]["num_shards"] == 4
        extract = next(
            s for s in metadata["processing_flow"]["stages"] if s["key"] == "extract"
        )
        assert extract["detail"] == "agentic · 4 shards (concurrent)"
        assert extract["fanout"] == 4

    def test_a_single_agent_run_is_still_reported_as_one(self):
        metadata, _ = _save({"Extraction/bedrock/m": {"inputTokens": 1}})
        assert "shard_trace" not in metadata
        extract = next(
            s for s in metadata["processing_flow"]["stages"] if s["key"] == "extract"
        )
        assert extract["detail"] == "agentic · single agent"

    def test_dropped_rows_reach_the_section_metadata_and_leave_metering(self):
        record = {
            "field": "days",
            "shard": 1,
            "page_start": 4,
            "page_end": 7,
            "count": 2,
        }
        metering = {
            "Extraction/bedrock/m": {"inputTokens": 1},
            "_shard_dropped_rows": [record],
        }
        metadata, result = _save(metering)
        assert metadata["shard_dropped_rows"] == [record]
        # ``result.metering``: ExtractionResult validation copies the dict passed in.
        assert "_shard_dropped_rows" not in result.metering
        assert "_shard_process_trace" not in result.metering


class TestInlineAssessmentAndCollationAlignment:
    def test_integrated_inline_assessment_is_pruned_with_the_data(self):
        """The extraction agent's inline confidence goes through the same prune."""
        real = {"RowID": 1, "Symbol": "AAPL", "Account": "X", "Qty": "5"}
        phantom = {"RowID": 2, "Symbol": None, "Account": None, "Qty": None}

        async def runner(*, shard_index, total_shards, payload, **kwargs):
            return Ledger(transactions=[Txn(**real), Txn(**phantom)]), {
                "metering": {
                    "_integrated_field_assessment": {
                        "transactions": [{"c": 0.1}, {"c": 0.2}]
                    }
                }
            }

        _fields, response = asyncio.run(
            extract_one_shard(
                shard_index=0,
                total_shards=1,
                payload=_payload(0, 3),
                model_id="m",
                data_format=Ledger,
                config=IDPConfig(),
                section_id="sec",
                shard_runner=runner,
            )
        )
        assessed = response["_shard_assessment"]["assessment"]["transactions"]
        assert assessed == [{"c": 0.1}]

    def test_a_misaligned_shard_before_the_last_refuses_collation(self):
        """A shard whose assessment rows do not match its kept data rows (for
        example one persisted under the earlier phantom rule) would shift every
        later row, so the section goes to the standalone Assessment step."""
        s1 = Ledger(
            transactions=[
                Txn(RowID=1, Symbol="AAPL", Account="X", Qty="5"),
                Txn(RowID=5),
                Txn(RowID=6, Symbol="GOOG", Account="Y", Qty="1"),
            ]
        )
        s2 = Ledger(transactions=[Txn(RowID=7, Symbol="S2", Account="Z", Qty="2")])
        results = [
            (
                s1,
                {
                    "_shard_assessment": {
                        "assessment": {"transactions": [{"c": 0.1}, {"c": 0.3}]},
                        "page_start": 0,
                    }
                },
            ),
            (
                s2,
                {
                    "_shard_assessment": {
                        "assessment": {"transactions": [{"c": 0.9}]},
                        "page_start": 4,
                    }
                },
            ),
        ]
        assert collate_shard_assessments(results, Ledger) is None

    @staticmethod
    def _ledger_shards(middle_assessment: dict, *, middle_rows: int = 2) -> list:
        """Three shards; the middle one's assessment is ``middle_assessment``."""
        rows = [
            Txn(RowID=i, Symbol=f"S{i}", Account="X", Qty="1")
            for i in range(1, middle_rows + 1)
        ]
        return [
            (
                Ledger(transactions=[Txn(RowID=0, Symbol="A", Account="X")]),
                {
                    "_shard_assessment": {
                        "assessment": {"transactions": [{"c": 0.1}]},
                        "page_start": 0,
                    }
                },
            ),
            (
                Ledger(transactions=rows),
                {
                    "_shard_assessment": {
                        "assessment": middle_assessment,
                        "page_start": 4,
                    }
                },
            ),
            (
                Ledger(transactions=[Txn(RowID=9, Symbol="Z", Account="Y")]),
                {
                    "_shard_assessment": {
                        "assessment": {"transactions": [{"c": 0.9}]},
                        "page_start": 8,
                    }
                },
            ),
        ]

    @pytest.mark.parametrize(
        "middle",
        [
            {},  # the key is missing
            {"transactions": None},
            {"transactions": {"c": 0.5}},  # not a list
        ],
    )
    def test_a_middle_shard_with_rows_but_no_confidence_list_refuses(self, middle):
        """The middle shard's two rows have no confidence rows, so the last
        shard's 0.9 would land on the middle shard's first row."""
        results = self._ledger_shards(middle)
        assert collate_shard_assessments(results, Ledger) is None

    @pytest.mark.parametrize("last", [{}, {"transactions": []}])
    def test_a_field_no_later_shard_has_confidence_rows_for_is_collated(self, last):
        """Nothing after the gap would shift (a later empty list adds no rows),
        so the confidence that exists is kept rather than discarded."""
        results = self._ledger_shards({})
        # The last shard keeps its row: an empty confidence list there is a tail
        # shortfall that reconciliation pads, not a shift.
        results[2][1]["_shard_assessment"]["assessment"] = last
        collated = collate_shard_assessments(results, Ledger)
        assert collated is not None
        assert collated[0]["transactions"] == [{"c": 0.1}]

    def test_a_middle_shard_with_rows_and_an_empty_list_refuses(self):
        results = self._ledger_shards({"transactions": []})
        assert collate_shard_assessments(results, Ledger) is None

    def test_the_refusal_names_the_field_and_the_step_that_scores_it(self, caplog):
        results = self._ledger_shards({})
        with caplog.at_level("WARNING", logger="idp_common.extraction.runtime"):
            assert collate_shard_assessments(results, Ledger) is None
        assert "['transactions']" in caplog.text
        assert "no assessment list" in caplog.text
        assert "standalone Assessment step" in caplog.text

    def test_a_scalar_whose_confidence_is_wrapped_in_a_list_does_not_refuse(self):
        """``total`` is not a row-aligned list, so its odd confidence shape must
        not discard the correctly aligned list fields' confidence."""
        results = [
            (
                Doc(total=5),
                {
                    "_shard_assessment": {
                        "assessment": {"total": [{"confidence": 0.9}]},
                        "page_start": 0,
                    }
                },
            ),
            (
                Doc(total=None),
                {
                    "_shard_assessment": {
                        "assessment": {"total": [{"confidence": 0.2}]},
                        "page_start": 4,
                    }
                },
            ),
        ]
        assert collate_shard_assessments(results, Doc) is not None

    def test_a_list_every_shard_returned_empty_does_not_refuse(self):
        """The merged list is [] whatever the confidence says, so nothing can
        land on the wrong row and the section keeps its inline confidence."""
        results = [
            (
                Ledger(transactions=[]),
                {
                    "_shard_assessment": {
                        "assessment": {"transactions": [{"c": 0.5}, {"c": 0.6}]},
                        "page_start": start,
                    }
                },
            )
            for start in (0, 4, 8)
        ]
        assert collate_shard_assessments(results, Ledger) is not None

    def test_a_middle_shard_with_no_rows_but_confidence_rows_refuses(self):
        """Its confidence rows are concatenated with nothing to score, so the
        last shard's rows would be scored with them."""
        results = self._ledger_shards(
            {"transactions": [{"c": 0.5}, {"c": 0.6}]}, middle_rows=0
        )
        assert collate_shard_assessments(results, Ledger) is None

    def test_a_short_last_shard_is_still_collated(self):
        """A mismatch in the last shard only moves the tail, which reconciliation
        pads; refusing it would discard confidence that is correctly aligned."""
        s1 = Ledger(transactions=[Txn(RowID=1, Symbol="A", Account="X")])
        s2 = Ledger(
            transactions=[
                Txn(RowID=2, Symbol="B", Account="Y"),
                Txn(RowID=3, Symbol="C", Account="Z"),
            ]
        )
        results = [
            (
                s1,
                {
                    "_shard_assessment": {
                        "assessment": {"transactions": [{"c": 0.1}]},
                        "page_start": 0,
                    }
                },
            ),
            (
                s2,
                {
                    "_shard_assessment": {
                        "assessment": {"transactions": [{"c": 0.2}]},
                        "page_start": 4,
                    }
                },
            ),
        ]
        collated = collate_shard_assessments(results, Ledger)
        assert collated is not None
        assert collated[0]["transactions"] == [{"c": 0.1}, {"c": 0.2}]

    def test_the_step_functions_merge_labels_its_runtime(self):
        """Drive the service's Distributed Map merge over two persisted shards."""
        from idp_common.extraction.runtime import NoopShardPersistence

        svc = ExtractionService(
            config=IDPConfig(
                **{"extraction": {"mode": "advanced", "agentic": {"enabled": True}}}
            )
        )
        shards = {
            (0, 3): {"extracted_fields": {"days": []}, "page_start": 0, "page_end": 3},
            (4, 7): {"extracted_fields": {"days": []}, "page_start": 4, "page_end": 7},
        }

        class _Store(NoopShardPersistence):
            def load(self, section_id, page_start, page_end):
                return shards.get((page_start, page_end))

        captured = {}

        def _capture(document, section, result, *args, **kwargs):
            captured["metering"] = dict(result.metering)

        section_info = SectionInfo(
            class_label="Report",
            sorted_page_ids=["1"],
            page_indices=[0],
            output_bucket="out",
            output_key="k",
            output_uri="s3://out/k",
            start_page=1,
            end_page=8,
        )
        payloads = [_payload(0, 3), _payload(4, 7)]
        doc = Document(id="d", input_key="d.pdf", output_bucket="out")
        with (
            patch.object(svc, "_validate_and_find_section", return_value=object()),
            patch.object(svc, "_prepare_section_info", return_value=section_info),
            patch.object(svc, "_prepare_section_context", return_value=True),
            patch.object(
                svc,
                "_build_agentic_shard_plan",
                return_value=("m", DrillingReport, payloads, None),
            ),
            patch.object(svc, "_transport_model", return_value=DrillingReport),
            patch.object(svc, "_persist_section_id", return_value="sec"),
            patch.object(
                svc,
                "_validate_and_maybe_escalate",
                side_effect=lambda **kw: (
                    kw["extracted_fields"],
                    kw["structured_data"],
                    None,
                    None,
                    True,
                ),
            ),
            patch.object(svc, "_check_extraction_completeness"),
            patch(
                "idp_common.extraction.service.required_null_paths",
                return_value=([], 0),
            ),
            patch.object(svc, "_save_results", side_effect=_capture),
        ):
            svc._class_schema = SCHEMA
            svc.merge_section_shards(doc, "1", persistence=_Store())
        trace = captured["metering"]["_shard_process_trace"]
        assert trace["runtime"] == "step_functions"
        assert trace["num_shards"] == 2
