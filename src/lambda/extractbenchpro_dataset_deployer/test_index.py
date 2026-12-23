# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ExtractBench Pro deployer: the stratified sample, the baselines it writes,
and the handler's answers to CloudFormation.

The handler must never fail the stack, so every path here ends in a SUCCESS
response. The boto3 clients are built at import, so the module gets a region and
fake credentials before it loads; every call that would reach AWS is a mock.
``pypdf`` is a Lambda requirement rather than a test dependency, so it is stubbed
when absent.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

pytestmark = pytest.mark.unit

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("TESTSET_BUCKET", "testset-bucket")
os.environ.setdefault("TRACKING_TABLE", "tracking-table")

try:  # pragma: no cover - depends on the environment
    import pypdf  # noqa: F401
except ImportError:  # pragma: no cover
    _stub = ModuleType("pypdf")
    _stub.PdfReader = MagicMock()  # type: ignore[attr-defined]
    sys.modules["pypdf"] = _stub

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_spec = importlib.util.spec_from_file_location(
    "extractbenchpro_dataset_deployer_index", _HERE / "index.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _case(category, n, values, pages=10):
    return {
        "category": category,
        "id": f"{category}/doc_{n:02d}",
        "values": values,
        "pages": pages,
    }


def _event(request="Create", **props):
    return {
        "RequestType": request,
        "ResourceProperties": {"DatasetVersion": "1.0", **props},
    }


def _sent(send):
    """The (status, data) of the one response the handler sent."""
    assert send.call_count == 1
    response = send.call_args.args[1]
    return response.status, response.data


# --- count_values -----------------------------------------------------------


def test_count_values_counts_leaves_of_nested_records():
    expected = {
        "a": 1,
        "b": {"c": "x", "d": None},
        "rows": [{"e": 1}, {"e": 2, "f": 3}],
    }
    assert mod.count_values(expected) == 6


def test_count_values_counts_nothing_in_empty_containers():
    assert mod.count_values({"rows": [], "obj": {}}) == 0
    assert mod.count_values("scalar") == 1


# --- stratified_sample ------------------------------------------------------


def test_allocation_is_a_quarter_rounded_half_up_with_a_minimum_of_two():
    cases = (
        [_case("interpretation_rules", i, i) for i in range(22)]  # 5.5 -> 6
        + [_case("custom_terminology", i, i) for i in range(14)]  # 3.5 -> 4
        + [_case("conditional_aggregation", i, i) for i in range(12)]  # 3
        + [_case("long_single_pages", i, i) for i in range(7)]  # 1.75 -> 2
        + [_case("charts_and_maps", i, i) for i in range(1)]  # fewer than the minimum
    )
    sample = mod.stratified_sample(cases)
    counts = {}
    for c in sample:
        counts[c["category"]] = counts.get(c["category"], 0) + 1
    assert counts == {
        "interpretation_rules": 6,
        "custom_terminology": 4,
        "conditional_aggregation": 3,
        "long_single_pages": 2,
        "charts_and_maps": 1,
    }


def test_picks_the_middle_of_each_interval_in_value_order():
    # Eight documents, two picks: intervals [0, 4) and [4, 8), middles 2 and 6.
    values = [70, 10, 50, 30, 80, 20, 60, 40]  # sorted: 10 20 30 40 50 60 70 80
    cases = [_case("relational_diagrams", i, v) for i, v in enumerate(values)]
    picked = [c["values"] for c in mod.stratified_sample(cases)]
    assert picked == [30, 70]


def test_ties_sort_by_pages_then_id_so_the_sample_is_stable():
    cases = [
        _case("charts_and_maps", 3, 5, pages=2),
        _case("charts_and_maps", 1, 5, pages=2),
        _case("charts_and_maps", 2, 5, pages=1),
        _case("charts_and_maps", 0, 5, pages=3),
    ]
    first = [c["id"] for c in mod.stratified_sample(cases)]
    second = [c["id"] for c in mod.stratified_sample(list(reversed(cases)))]
    # Sorted: doc_02 (1 page), doc_01, doc_03 (2 pages, by id), doc_00 (3 pages).
    assert first == second == ["charts_and_maps/doc_01", "charts_and_maps/doc_00"]


def test_subsets_come_out_in_the_dataset_order():
    cases = [_case("long_single_pages", i, i) for i in range(2)] + [
        _case("interpretation_rules", i, i) for i in range(2)
    ]
    order = [c["category"] for c in mod.stratified_sample(cases)]
    assert order == ["interpretation_rules"] * 2 + ["long_single_pages"] * 2


# --- baseline_for -----------------------------------------------------------


def test_baseline_is_one_section_of_the_documents_own_class():
    case = {"id": "long_single_pages/wireline_log_01"}
    expected = {"depth": [1, 2]}
    assert mod.baseline_for(case, expected, 3) == {
        "document_class": {"type": "wireline_log_01"},
        "split_document": {"page_indices": [0, 1, 2]},
        "inference_result": expected,
    }


# --- deploy_dataset ---------------------------------------------------------


def test_deploy_writes_both_sets_and_copies_the_sample(tmp_path):
    cases = [
        {
            "id": f"charts_and_maps/doc_{i:02d}",
            "category": "charts_and_maps",
            "pdf": f"docs/charts_and_maps/doc_{i:02d}.pdf",
            "expected_output": json.dumps({"v": list(range(i + 1))}),
        }
        for i in range(4)
    ]
    s3 = MagicMock()
    reader = SimpleNamespace(pages=[object(), object()])
    with (
        patch.object(mod, "s3_client", s3),
        patch.object(mod, "load_cases", return_value=cases),
        patch.object(
            mod, "_download", side_effect=lambda p, d: Path(d).write_bytes(b"%PDF")
        ),
        patch.object(mod, "PdfReader", return_value=reader),
        patch.object(mod, "create_testset_record") as record,
        patch.object(mod.tempfile, "mkdtemp", return_value=str(tmp_path)),
    ):
        result = mod.deploy_dataset(
            "1.0", {mod.FULL_ID: "full", mod.STRATIFIED_ID: "strat"}
        )

    assert result["FileCount"] == 4 and result["StratifiedFileCount"] == 2
    assert result["TotalPages"] == 8 and result["SkippedCount"] == 0
    uploaded = sorted(c.args[2] for c in s3.upload_file.call_args_list)
    assert uploaded == [f"extractbenchpro/input/doc_{i:02d}.pdf" for i in range(4)]
    baseline = json.loads(s3.put_object.call_args_list[0].kwargs["Body"])
    assert baseline["document_class"] == {"type": "doc_00"}
    assert baseline["split_document"] == {"page_indices": [0, 1]}
    copied = sorted(c.kwargs["Key"] for c in s3.copy_object.call_args_list)
    assert copied == sorted(
        f"extractbenchpro-stratified/{k}"
        for stem in ("doc_01", "doc_03")
        for k in (f"input/{stem}.pdf", f"baseline/{stem}.pdf/sections/1/result.json")
    )
    assert [c.args[:4] for c in record.call_args_list] == [
        (mod.FULL_ID, "1.0", "full", 4),
        (mod.STRATIFIED_ID, "1.0", "strat", 2),
    ]


def test_a_document_that_fails_is_skipped_not_fatal(tmp_path):
    cases = [
        {
            "id": "charts_and_maps/bad",
            "category": "charts_and_maps",
            "pdf": "x.pdf",
            "expected_output": "{",
        },
    ]
    with (
        patch.object(mod, "s3_client", MagicMock()),
        patch.object(mod, "load_cases", return_value=cases),
        patch.object(
            mod, "_download", side_effect=lambda p, d: Path(d).write_bytes(b"%PDF")
        ),
        patch.object(mod, "PdfReader", return_value=SimpleNamespace(pages=[1])),
        patch.object(mod, "create_testset_record"),
        patch.object(mod, "create_failed_testset_record"),
        patch.object(mod.tempfile, "mkdtemp", return_value=str(tmp_path)),
    ):
        result = mod.deploy_dataset("1.0", {mod.FULL_ID: "", mod.STRATIFIED_ID: ""})
    assert result["FileCount"] == 0 and result["SkippedCount"] == 1


def test_a_partial_download_registers_no_stratified_sample(tmp_path):
    # One document of eight fails. The sample is ranked within its subset, so
    # drawing it from the other seven would pick different documents than a
    # complete download does; the stratified set is marked FAILED instead.
    cases = [
        {
            "id": f"charts_and_maps/doc_{i:02d}",
            "category": "charts_and_maps",
            "pdf": f"docs/charts_and_maps/doc_{i:02d}.pdf",
            "expected_output": "{" if i == 3 else json.dumps({"v": list(range(i + 1))}),
        }
        for i in range(8)
    ]
    s3 = MagicMock()
    with (
        patch.object(mod, "s3_client", s3),
        patch.object(mod, "load_cases", return_value=cases),
        patch.object(
            mod, "_download", side_effect=lambda p, d: Path(d).write_bytes(b"%PDF")
        ),
        patch.object(mod, "PdfReader", return_value=SimpleNamespace(pages=[1])),
        patch.object(mod, "create_testset_record") as record,
        patch.object(mod, "create_failed_testset_record") as failed,
        patch.object(mod.tempfile, "mkdtemp", return_value=str(tmp_path)),
    ):
        result = mod.deploy_dataset("1.0", {mod.FULL_ID: "f", mod.STRATIFIED_ID: "s"})

    assert result["FileCount"] == 7 and result["SkippedCount"] == 1
    assert result["StratifiedFileCount"] == 0
    s3.copy_object.assert_not_called()
    assert len(record.call_args_list) == 1
    full = record.call_args_list[0]
    assert full.args[0] == mod.FULL_ID and full.args[3] == 7
    assert full.args[2].startswith("⚠️ Incomplete: 1 of 8 documents")
    assert full.kwargs["missing"] == 1
    assert failed.call_count == 1
    assert failed.call_args.args[:2] == (mod.STRATIFIED_ID, "1.0")
    assert "1 of 8 documents" in failed.call_args.args[2]


def test_a_failed_sample_copy_keeps_the_full_set(tmp_path):
    # Every document deployed, then one copy into the stratified folder fails.
    # The full set is published as complete; only the sample is marked FAILED.
    cases = [
        {
            "id": f"charts_and_maps/doc_{i:02d}",
            "category": "charts_and_maps",
            "pdf": f"docs/charts_and_maps/doc_{i:02d}.pdf",
            "expected_output": json.dumps({"v": list(range(i + 1))}),
        }
        for i in range(4)
    ]
    s3 = MagicMock()
    s3.copy_object.side_effect = ClientError(
        {"Error": {"Code": "SlowDown", "Message": "slow down"}}, "CopyObject"
    )
    with (
        patch.object(mod, "s3_client", s3),
        patch.object(mod, "load_cases", return_value=cases),
        patch.object(
            mod, "_download", side_effect=lambda p, d: Path(d).write_bytes(b"%PDF")
        ),
        patch.object(mod, "PdfReader", return_value=SimpleNamespace(pages=[1])),
        patch.object(mod, "create_testset_record") as record,
        patch.object(mod, "create_failed_testset_record") as failed,
        patch.object(mod.tempfile, "mkdtemp", return_value=str(tmp_path)),
    ):
        result = mod.deploy_dataset("1.0", {mod.FULL_ID: "f", mod.STRATIFIED_ID: "s"})

    assert result["FileCount"] == 4 and result["StratifiedFileCount"] == 0
    assert [(c.args[:4], c.kwargs) for c in record.call_args_list] == [
        ((mod.FULL_ID, "1.0", "f", 4), {"missing": 0})
    ]
    assert failed.call_args.args[:2] == (mod.STRATIFIED_ID, "1.0")
    assert "copying the sample failed" in failed.call_args.args[2]


# --- handler ----------------------------------------------------------------


def test_delete_keeps_the_data_and_succeeds():
    with (
        patch.object(mod.custom_resource, "send") as send,
        patch.object(mod, "deploy_dataset") as deploy,
    ):
        mod.handler(_event("Delete"), None)
    assert _sent(send) == (mod.custom_resource.SUCCESS, {})
    deploy.assert_not_called()


def test_an_already_deployed_version_only_refreshes_descriptions():
    with (
        patch.object(mod.custom_resource, "send") as send,
        patch.object(mod, "check_existing_version", return_value=True),
        patch.object(mod, "update_description_only") as update,
        patch.object(mod, "deploy_dataset") as deploy,
    ):
        mod.handler(
            _event(DatasetDescription="full", StratifiedDescription="strat"), None
        )
    status, data = _sent(send)
    assert status == mod.custom_resource.SUCCESS and "already exists" in data["Message"]
    assert sorted(c.args for c in update.call_args_list) == [
        (mod.FULL_ID, "full"),
        (mod.STRATIFIED_ID, "strat"),
    ]
    deploy.assert_not_called()


def _table_with_rows(rows):
    """A tracking table whose get_item answers from ``rows`` (test set id -> row)."""
    table = MagicMock()

    def get_item(Key):
        row = rows.get(Key["PK"].split("#", 1)[1])
        return {"Item": row} if row else {}

    table.get_item.side_effect = get_item
    return table


def test_an_id_held_by_another_set_is_left_alone_and_nothing_is_claimed():
    # The full set's id is free; the stratified id belongs to a user's set.
    table = _table_with_rows({mod.STRATIFIED_ID: {"source": "uploaded"}})
    with (
        patch.object(mod.custom_resource, "send") as send,
        patch.object(mod, "check_existing_version", return_value=False),
        patch.object(mod.dynamodb, "Table", return_value=table),
        patch.object(mod, "deploy_dataset") as deploy,
    ):
        mod.handler(_event(), None)
    status, data = _sent(send)
    assert status == mod.custom_resource.SUCCESS and data["Status"] == "ID_IN_USE"
    assert (
        mod.STRATIFIED_ID in data["Message"]
        and mod.FULL_ID + "," not in data["Message"]
    )
    deploy.assert_not_called()
    # Neither id was claimed, so no row is left UPDATING for the free one.
    table.put_item.assert_not_called()


def test_a_set_created_between_the_check_and_the_claim_is_still_refused():
    table = _table_with_rows({})
    table.put_item.side_effect = [
        None,
        ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem"),
    ]
    with (
        patch.object(mod.custom_resource, "send") as send,
        patch.object(mod, "check_existing_version", return_value=False),
        patch.object(mod.dynamodb, "Table", return_value=table),
        patch.object(mod, "deploy_dataset") as deploy,
    ):
        mod.handler(_event(), None)
    status, data = _sent(send)
    assert status == mod.custom_resource.SUCCESS and data["Status"] == "ID_IN_USE"
    assert mod.STRATIFIED_ID in data["Message"]
    deploy.assert_not_called()


def test_this_deployers_own_rows_do_not_count_as_held():
    table = _table_with_rows(
        {tid: {"source": mod.DATASET_SOURCE} for tid in mod.TEST_SETS}
    )
    with (
        patch.object(mod.custom_resource, "send") as send,
        patch.object(mod, "check_existing_version", return_value=False),
        patch.object(mod.dynamodb, "Table", return_value=table),
        patch.object(mod, "deploy_dataset", return_value={"FileCount": 100}) as deploy,
    ):
        mod.handler(_event(), None)
    assert _sent(send) == (mod.custom_resource.SUCCESS, {"FileCount": 100})
    deploy.assert_called_once()
    for call in table.put_item.call_args_list:
        assert call.kwargs["Item"]["status"] == "UPDATING"
        assert call.kwargs["Item"]["configVersion"] == "extractbenchpro"
        assert "attribute_not_exists(PK)" in call.kwargs["ConditionExpression"]


def test_deployment_stops_before_the_lambda_timeout(tmp_path):
    cases = [
        {"id": f"charts_and_maps/doc_{i}", "category": "charts_and_maps", "pdf": "x"}
        for i in range(3)
    ]
    with (
        patch.object(mod, "load_cases", return_value=cases),
        patch.object(mod, "_download") as download,
        patch.object(mod.tempfile, "mkdtemp", return_value=str(tmp_path)),
    ):
        with pytest.raises(mod.OutOfTime, match="0 of 3 documents"):
            mod.deploy_dataset(
                "1.0",
                {mod.FULL_ID: "", mod.STRATIFIED_ID: ""},
                lambda: mod.RESERVE_MILLIS - 1,
            )
    download.assert_not_called()


def test_running_out_of_time_still_answers_cloudformation():
    context = SimpleNamespace(get_remaining_time_in_millis=lambda: 1_000)
    with (
        patch.object(mod.custom_resource, "send") as send,
        patch.object(mod, "check_existing_version", return_value=False),
        patch.object(mod, "held_by_another_set", return_value=False),
        patch.object(mod, "claim_all", return_value=[]),
        patch.object(mod, "load_cases", return_value=[{"id": "a/b", "pdf": "x"}]),
        patch.object(mod, "create_failed_testset_record") as failed,
    ):
        mod.handler(_event(), context)
    status, data = _sent(send)
    assert (
        status == mod.custom_resource.SUCCESS and data["Status"] == "DEPLOYMENT_FAILED"
    )
    assert "next stack update" in data["Message"]
    assert [c.args[0] for c in failed.call_args_list] == [
        mod.FULL_ID,
        mod.STRATIFIED_ID,
    ]


def test_a_failed_deployment_writes_failed_rows_and_still_succeeds():
    with (
        patch.object(mod.custom_resource, "send") as send,
        patch.object(mod, "check_existing_version", return_value=False),
        patch.object(mod, "held_by_another_set", return_value=False),
        patch.object(mod, "claim_all", return_value=[]),
        patch.object(mod, "deploy_dataset", side_effect=RuntimeError("HF is down")),
        patch.object(mod, "create_failed_testset_record") as failed,
    ):
        mod.handler(_event(), None)
    status, data = _sent(send)
    assert (
        status == mod.custom_resource.SUCCESS and data["Status"] == "DEPLOYMENT_FAILED"
    )
    assert "HF is down" in data["Message"]
    assert [c.args[0] for c in failed.call_args_list] == [
        mod.FULL_ID,
        mod.STRATIFIED_ID,
    ]


def test_check_existing_version_needs_a_completed_row_and_files():
    table = MagicMock()
    s3 = MagicMock()
    s3.list_objects_v2.return_value = {"KeyCount": 1}
    with (
        patch.object(mod.dynamodb, "Table", return_value=table),
        patch.object(mod, "s3_client", s3),
    ):
        table.get_item.return_value = {
            "Item": {"datasetVersion": "1.0", "status": "COMPLETED"}
        }
        assert mod.check_existing_version(mod.FULL_ID, "1.0") is True
        assert mod.check_existing_version(mod.FULL_ID, "2.0") is False
        table.get_item.return_value = {
            "Item": {"datasetVersion": "1.0", "status": "UPDATING"}
        }
        assert mod.check_existing_version(mod.FULL_ID, "1.0") is False
        table.get_item.return_value = {
            "Item": {"datasetVersion": "1.0", "status": "COMPLETED"}
        }
        s3.list_objects_v2.return_value = {"KeyCount": 0}
        assert mod.check_existing_version(mod.FULL_ID, "1.0") is False
        # A published set that is missing documents is deployed again.
        s3.list_objects_v2.return_value = {"KeyCount": 1}
        table.get_item.return_value = {
            "Item": {"datasetVersion": "1.0", "status": "COMPLETED", "missingCount": 3}
        }
        assert mod.check_existing_version(mod.FULL_ID, "1.0") is False
