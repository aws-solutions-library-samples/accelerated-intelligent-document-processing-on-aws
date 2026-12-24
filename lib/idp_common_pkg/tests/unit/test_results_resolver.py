# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0


import gzip
import importlib.util
import json
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock, patch

import pytest

from idp_common import testrun_status as trs

# Mock boto3 before importing the Lambda module to prevent NoRegionError
# The Lambda creates boto3 clients at module level which requires AWS region
with patch("boto3.resource") as mock_resource, patch("boto3.client") as mock_client:
    mock_resource.return_value = Mock()
    mock_client.return_value = Mock()

    # Import the specific lambda module using importlib to avoid conflicts
    spec = importlib.util.spec_from_file_location(
        "results_index",
        os.path.join(
            os.path.dirname(__file__),
            "../../../../nested/api-resolvers/src/lambda/test_results_resolver/index.py",
        ),
    )
    if spec is None or spec.loader is None:
        raise ImportError("Could not load test_results_resolver module")
    index = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(index)


@pytest.mark.unit
def test_get_test_results_structure():
    """Test test results data structure"""
    test_run_id = "test-run-123"
    metadata = {
        "TestSetName": "lending-test",
        "Status": "COMPLETE",
        "FilesCount": 2,
        "CompletedFiles": 2,
        "FailedFiles": 0,
        "CreatedAt": "2025-01-01T00:00:00Z",
    }

    result = {
        "testRunId": test_run_id,
        "testSetName": metadata.get("TestSetName"),
        "status": metadata.get("Status"),
        "totalFiles": metadata.get("FilesCount", 0),
        "completedFiles": metadata.get("CompletedFiles", 0),
        "failedFiles": metadata.get("FailedFiles", 0),
        "overallAccuracy": 85.5,
        "averageConfidence": 78.2,
        "accuracyBreakdown": {
            "precision": 0.95,
            "recall": 0.90,
            "f1_score": 0.925,
            "false_alarm_rate": 0.05,
            "false_discovery_rate": 0.03,
        },
        "totalCost": 12.45,
        "createdAt": metadata.get("CreatedAt"),
    }

    assert result["testRunId"] == "test-run-123"
    assert result["testSetName"] == "lending-test"
    assert result["status"] == "COMPLETE"
    assert result["totalFiles"] == 2
    assert result["accuracyBreakdown"]["precision"] == 0.95
    assert result["accuracyBreakdown"]["f1_score"] == 0.925


# NOTE: These tests are commented out as they test the old Parquet-based cost retrieval
# which has been replaced with Athena-based queries in the test_results_resolver Lambda

# @pytest.mark.unit
# @patch.dict(os.environ, {"REPORTING_BUCKET": "test-bucket"})
# @patch("boto3.client")
# @patch("pyarrow.parquet.read_table")
# @patch("pyarrow.fs.S3FileSystem")
# @patch("pyarrow.compute.equal")
# def test_get_document_costs_from_parquet_success(
#     mock_pc_equal, mock_s3fs, mock_read_table, mock_boto3
# ):
#     """Test successful Parquet cost retrieval"""
#     pass

# @pytest.mark.unit
# @patch.dict(os.environ, {"REPORTING_BUCKET": "test-bucket"})
# @patch("boto3.client")
# def test_get_document_costs_no_files_found(mock_boto3):
#     """Test when no Parquet files are found"""
#     pass

# @pytest.mark.unit
# @patch.dict(os.environ, {"REPORTING_BUCKET": ""})
# def test_get_document_costs_no_bucket():
#     """Test when REPORTING_BUCKET is not set"""
#     pass


@pytest.mark.unit
def test_accuracy_breakdown_structure():
    """Test accuracy breakdown data structure"""
    accuracy_breakdown = {
        "precision": 0.95,
        "recall": 0.90,
        "f1_score": 0.925,
        "false_alarm_rate": 0.05,
        "false_discovery_rate": 0.03,
    }

    # Verify all expected metrics are present
    expected_metrics = [
        "precision",
        "recall",
        "f1_score",
        "false_alarm_rate",
        "false_discovery_rate",
    ]
    for metric in expected_metrics:
        assert metric in accuracy_breakdown
        assert isinstance(accuracy_breakdown[metric], float)
        assert 0 <= accuracy_breakdown[metric] <= 1


@pytest.mark.unit
def test_get_test_run_status_evaluating():
    """Test test run status with EVALUATING state"""
    test_run_status = {
        "testRunId": "test-run-456",
        "status": "EVALUATING",
        "filesCount": 3,
        "completedFiles": 2,
        "failedFiles": 0,
        "evaluatingFiles": 1,
        "progress": 66.7,
    }

    assert test_run_status["status"] == "EVALUATING"
    assert test_run_status["completedFiles"] == 2
    assert test_run_status["evaluatingFiles"] == 1
    assert test_run_status["progress"] == 66.7


@pytest.mark.unit
def test_get_test_run_status_partial_complete():
    """Test test run status with PARTIAL_COMPLETE state"""
    test_run_status = {
        "testRunId": "test-run-789",
        "status": "PARTIAL_COMPLETE",
        "filesCount": 5,
        "completedFiles": 3,
        "failedFiles": 2,
        "evaluatingFiles": 0,
        "progress": 60.0,
    }

    assert test_run_status["status"] == "PARTIAL_COMPLETE"
    assert test_run_status["completedFiles"] == 3
    assert test_run_status["failedFiles"] == 2
    assert test_run_status["evaluatingFiles"] == 0
    assert test_run_status["progress"] == 60.0


@pytest.mark.unit
def test_compare_test_runs_structure():
    """Test test run comparison structure"""
    results = {
        "run-1": {"overall_accuracy": 85.5, "total_cost": 12.45},
        "run-2": {"overall_accuracy": 90.2, "total_cost": 15.30},
    }

    metrics_comparison = [
        {
            "metric": "Overall Accuracy",
            "values": {
                k: f"{v.get('overall_accuracy', 0)}%" for k, v in results.items()
            },
        },
        {
            "metric": "Total Cost",
            "values": {k: f"${v.get('total_cost', 0)}" for k, v in results.items()},
        },
    ]

    assert len(metrics_comparison) == 2
    assert metrics_comparison[0]["values"]["run-1"] == "85.5%"
    assert metrics_comparison[1]["values"]["run-2"] == "$15.3"


@pytest.mark.unit
def test_build_comparator_diff_flags_source_change():
    """A leaf that stayed on the same comparator+threshold but flipped from
    operator-configured to auto-inferred (the operator removed the
    annotation and Stickler's native inference now decides) is a real
    change even though the numbers are the same. The panel must show it.
    """
    runs = {
        "run-a": {
            "invoice_id": {
                "comparator": "ExactComparator",
                "threshold": 1.0,
                "source": "configured",
                "why": None,
            }
        },
        "run-b": {
            "invoice_id": {
                "comparator": "ExactComparator",
                "threshold": 1.0,
                "source": "auto-inferred",
                "why": ["name-token:invoice_id -> ExactComparator@1.0"],
            }
        },
    }
    diff = index._build_comparator_diff(runs)
    assert len(diff) == 1
    assert diff[0]["attribute"] == "invoice_id"
    assert diff[0]["entries"]["run-a"]["source"] == "configured"
    assert diff[0]["entries"]["run-b"]["source"] == "auto-inferred"


@pytest.mark.unit
def test_build_comparator_diff_ignores_identical_signatures():
    """When every leaf's (comparator, threshold, source) triple agrees
    across runs the diff is empty and the panel stays hidden. ``why``
    variance alone must not surface a row — the trace is informational
    and its phrasing can differ without implying a scoring change.
    """
    runs = {
        "run-a": {
            "amount": {
                "comparator": "NumericComparator",
                "threshold": 0.95,
                "source": "auto-inferred",
                "why": ["name-token:amount -> NumericComparator@0.95"],
            }
        },
        "run-b": {
            "amount": {
                "comparator": "NumericComparator",
                "threshold": 0.95,
                "source": "auto-inferred",
                # Different phrasing, same decision — must not trigger a row.
                "why": ["type:float -> NumericComparator@0.95"],
            }
        },
    }
    assert index._build_comparator_diff(runs) == []


@pytest.mark.unit
def test_build_comparator_diff_flags_missing_side():
    """An attribute present in only one run is schema-shape drift — surface
    it alongside comparator drift so the operator sees BOTH kinds of
    change in one panel."""
    runs = {
        "run-a": {
            "new_field": {
                "comparator": "LevenshteinComparator",
                "threshold": 0.7,
                "source": "auto-inferred",
            }
        },
        "run-b": {},
    }
    diff = index._build_comparator_diff(runs)
    assert len(diff) == 1
    assert diff[0]["entries"]["run-a"]["comparator"] == "LevenshteinComparator"
    assert diff[0]["entries"]["run-b"] is None


@pytest.mark.unit
def test_build_comparator_diff_needs_two_runs():
    """Diff over one run (or zero) is meaningless — return empty."""
    assert index._build_comparator_diff({"only-run": {"x": {"comparator": "X"}}}) == []
    assert index._build_comparator_diff({}) == []


@pytest.mark.unit
def test_build_comparator_diff_ignores_source_on_cross_version_compare():
    """Runs written before STICKLER_RESULT_VERSION 3.0 had no
    ``inference_source`` field. Including ``source`` in the diff signature
    unconditionally would flip every attribute to "changed" purely because
    one side reads ``None`` and the other reads ``"configured"`` / ``"auto-
    inferred"`` — drowning the panel in false rows during an upgrade
    window. The signature must omit the source axis whenever any entry
    lacks a source, so real comparator/threshold drift remains visible
    while the pseudo-drift of a missing field is suppressed.
    """
    runs = {
        "old-run": {
            "invoice_id": {
                "comparator": "ExactComparator",
                "threshold": 1.0,
                "source": None,  # pre-3.0 results.json — no inference_source
            }
        },
        "new-run": {
            "invoice_id": {
                "comparator": "ExactComparator",
                "threshold": 1.0,
                "source": "auto-inferred",
            }
        },
    }
    diff = index._build_comparator_diff(runs)
    assert diff == [], (
        "Cross-version compare with identical (comparator, threshold) must "
        "not report a change purely because one side has no source"
    )


@pytest.mark.unit
def test_iter_completed_doc_keys_is_deterministic():
    """Sample-doc selection must be deterministic so two runs of the same
    test set converge on the same representative document (otherwise the
    Comparator Changes panel reports one-sided drift purely because the
    sampler picked differently-shaped docs).

    Implementation reads ``Files`` from ``testrun#{id}`` metadata and
    ``batch_get_item``s the ``doc#{run_id}/{file_name}`` rows — the
    earlier unbounded ``Scan`` version exceeded the 29s API Gateway
    ceiling on mature tracking tables. The ``Files`` list is sorted
    before iteration to give the same determinism the Scan version
    obtained by sorting Scan results.
    """
    fake_client = Mock()
    # testrun#{id} metadata read — ``Files`` in reverse-lex order to prove
    # the sampler sorts before iterating
    fake_client.get_item.return_value = {
        "Item": {
            "Files": {
                "L": [
                    {"S": "zeta.pdf"},
                    {"S": "alpha.pdf"},
                    {"S": "mu.pdf"},
                    {"S": "skip-me.pdf"},
                ]
            }
        }
    }
    # doc# BatchGetItem — one entry is FAILED and must be skipped
    fake_client.batch_get_item.return_value = {
        "Responses": {
            "T": [
                {
                    "ObjectKey": {"S": "runid/alpha.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
                {
                    "ObjectKey": {"S": "runid/mu.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
                {
                    "ObjectKey": {"S": "runid/skip-me.pdf"},
                    "EvaluationStatus": {"S": "FAILED"},
                },
                {
                    "ObjectKey": {"S": "runid/zeta.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
            ]
        }
    }
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_bounded", fake_client),
    ):
        keys = list(index._iter_completed_doc_keys("runid", limit=3))
    assert keys == ["runid/alpha.pdf", "runid/mu.pdf", "runid/zeta.pdf"], (
        "Sample doc selection must be lexicographically deterministic so "
        "two runs of the same test set pick the same representative doc"
    )


@pytest.mark.unit
def test_iter_completed_doc_keys_accepts_files_stored_as_string_set():
    """The test_runner writes ``Files`` as a Python list (DDB ``L`` type)
    via the resource client, but some legacy runs and manual DDB imports
    stored it as a string set (``SS`` type). Reading only the ``L`` shape
    would silently blank the Comparator Changes panel for those runs
    with no visible cause — accept both shapes.
    """
    fake_client = Mock()
    # ``SS`` (string set) shape rather than the ``L`` shape the fixture uses.
    fake_client.get_item.return_value = {
        "Item": {
            "Files": {"SS": ["zeta.pdf", "alpha.pdf", "mu.pdf"]},
        }
    }
    fake_client.batch_get_item.return_value = {
        "Responses": {
            "T": [
                {
                    "ObjectKey": {"S": "runid/alpha.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
                {
                    "ObjectKey": {"S": "runid/mu.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
                {
                    "ObjectKey": {"S": "runid/zeta.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
            ]
        }
    }
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_bounded", fake_client),
    ):
        keys = list(index._iter_completed_doc_keys("runid", limit=3))
    assert keys == ["runid/alpha.pdf", "runid/mu.pdf", "runid/zeta.pdf"]


@pytest.mark.unit
def test_iter_completed_doc_keys_dedupes_files_before_batch_get():
    """DynamoDB rejects a ``BatchGetItem`` request that contains
    duplicate keys with a ``ValidationException`` — so a ``Files`` list
    with any repeated entry (from a re-upload without cleanup, or a
    manual DDB edit) used to fail the entire request and reduce the
    Comparator Changes panel to empty for the run. The sampler now
    dedupes ``Files`` before building the batch keys.
    """
    fake_client = Mock()
    # Deliberate duplicate — ``alpha.pdf`` appears twice.
    fake_client.get_item.return_value = {
        "Item": {
            "Files": {
                "L": [
                    {"S": "alpha.pdf"},
                    {"S": "alpha.pdf"},
                    {"S": "beta.pdf"},
                ]
            }
        }
    }
    fake_client.batch_get_item.return_value = {
        "Responses": {
            "T": [
                {
                    "ObjectKey": {"S": "runid/alpha.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
                {
                    "ObjectKey": {"S": "runid/beta.pdf"},
                    "EvaluationStatus": {"S": "COMPLETED"},
                },
            ]
        }
    }
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_bounded", fake_client),
    ):
        keys = list(index._iter_completed_doc_keys("runid", limit=5))

    # Only one BatchGetItem call, with distinct keys — no duplicate keys
    # were passed to DDB even though the Files list had a repeat.
    assert fake_client.batch_get_item.call_count == 1
    submitted_keys = fake_client.batch_get_item.call_args.kwargs["RequestItems"]["T"][
        "Keys"
    ]
    submitted_pks = [k["PK"]["S"] for k in submitted_keys]
    assert submitted_pks == list(dict.fromkeys(submitted_pks)), (
        "Deduped submission — DDB rejects duplicate keys in one batch"
    )
    assert keys == ["runid/alpha.pdf", "runid/beta.pdf"]


@pytest.mark.unit
def test_batch_get_test_run_items_retries_unprocessed_keys():
    """``getTestRuns`` was timing out at the AppSync 20s resolver ceiling
    on any stack that had accumulated a few hundred test runs, because the
    per-batch BatchGetItem loop was sequential AND dropped
    ``UnprocessedKeys`` silently. The retry loop must re-issue unprocessed
    keys until they resolve (or the retry budget is exhausted) — otherwise
    a throttled batch under load returns a shorter test-run list than the
    GSI actually contains.
    """
    # ``ddb_list`` is the direct client: typed keys in, typed rows out, and
    # the helper hands back plain values.
    responses = [
        {
            "Responses": {"T": [{"PK": {"S": "testrun#a"}}]},
            "UnprocessedKeys": {
                "T": {"Keys": [{"PK": {"S": "testrun#b"}, "SK": {"S": "metadata"}}]}
            },
        },
        {
            "Responses": {"T": [{"PK": {"S": "testrun#b"}}]},
            "UnprocessedKeys": {},
        },
    ]
    fake_client = Mock()
    fake_client.batch_get_item.side_effect = responses
    with (
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "sleep"),
    ):
        keys = [
            {"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}},
            {"PK": {"S": "testrun#b"}, "SK": {"S": "metadata"}},
        ]
        items = index._batch_get_test_run_items(keys, "T")
    assert fake_client.batch_get_item.call_count == 2, (
        "UnprocessedKeys must be re-issued rather than silently dropped"
    )
    assert {item["PK"] for item in items} == {"testrun#a", "testrun#b"}


@pytest.mark.unit
def test_batch_get_test_run_items_reads_only_the_list_fields():
    """#2364: full rows, with their cached metrics and captured configuration,
    came to 12-17 MB for 100 runs and took ``getTestRuns`` past the dispatcher's
    20 s. Every BatchGetItem call, the retry of unprocessed keys included, must
    ask for the list projection."""
    fake_client = Mock()
    fake_client.batch_get_item.side_effect = [
        {
            "Responses": {"T": [{"PK": {"S": "testrun#a"}}]},
            # DynamoDB returns the projection with the keys; the fake does not, so
            # the retry has to add it itself.
            "UnprocessedKeys": {
                "T": {"Keys": [{"PK": {"S": "testrun#b"}, "SK": {"S": "metadata"}}]}
            },
        },
        {"Responses": {"T": [{"PK": {"S": "testrun#b"}}]}, "UnprocessedKeys": {}},
    ]
    keys = [
        {"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}},
        {"PK": {"S": "testrun#b"}, "SK": {"S": "metadata"}},
    ]
    with (
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "sleep"),
    ):
        index._batch_get_test_run_items(keys, "T")

    assert fake_client.batch_get_item.call_count == 2
    for call in fake_client.batch_get_item.call_args_list:
        request = call.kwargs["RequestItems"]["T"]
        assert (
            request["ProjectionExpression"]
            == (index._TEST_RUN_LIST_PROJECTION["ProjectionExpression"])
        )
        assert (
            request["ExpressionAttributeNames"]
            == (index._TEST_RUN_LIST_PROJECTION["ExpressionAttributeNames"])
        )


class _RecordingRow(dict):
    """A run row that records which attributes are read from it."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.read = set()

    def get(self, key, default=None):
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.add(key)
        return super().__getitem__(key)


@pytest.mark.unit
def test_test_run_list_projection_covers_every_field_the_list_reads():
    """A field the list or the status badge reads must be in the projection, or
    it reads as absent on every row (#2364)."""
    # A status that reaches the ``testRunResult`` test, and no ``Purpose``, so
    # both the ``Purpose`` and the ``Context`` reads happen.
    status = sorted(trs.METRICS_ELIGIBLE_STATUSES)[0]
    row = _RecordingRow(
        TestRunId="run-1", Status=status, CreatedAt="2026-01-01T00:00:00Z"
    )

    index._build_test_run_list([row])

    projected = set(index._TEST_RUN_LIST_FIELDS) | {"testRunResult"}
    assert row.read <= projected, (
        f"read but not projected: {sorted(row.read - projected)}"
    )


def _project(row, projection):
    """``row`` as DynamoDB returns it under ``projection``.

    A path returns its value only if every step exists, and a map holding none of
    the projected keys is left out, as DynamoDB does. A NULL value is returned.
    Also fails on what DynamoDB rejects, which ``_batch_get_test_run_items`` would
    swallow into an empty list: a name that is not a placeholder, an undefined
    placeholder, or a defined one the expression does not use.
    """
    names = projection["ExpressionAttributeNames"]
    paths = [
        p.strip().split(".") for p in projection["ProjectionExpression"].split(",")
    ]
    used = {step for path in paths for step in path}
    assert all(step.startswith("#") for step in used)
    assert used == set(names), f"undefined or unused: {used ^ set(names)}"

    out = {}
    for path in paths:
        steps = [names[step] for step in path]
        value = row
        for name in steps:
            if not isinstance(value, dict) or name not in value:
                break
            value = value[name]
        else:
            target = out
            for name in steps[:-1]:
                target = target.setdefault(name, {})
            target[steps[-1]] = value
    return out


def _cache_the_current_writer_stores():
    """The ``testRunResult`` ``handle_cache_update_request`` stores for an
    aggregation that found nothing, the emptiest cache it writes."""
    mock_table = Mock()
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "_aggregate_test_run_metrics", return_value={}),
    ):
        index.handle_cache_update_request(
            {"Records": [{"body": json.dumps({"testRunId": "run-1"})}]}, None
        )
    return mock_table.update_item.call_args.kwargs["ExpressionAttributeValues"][
        ":metrics"
    ]


# Every other shape ``testRunResult`` has been stored in, by the commit that
# introduced it. A run cached then and not opened since still holds it. Values are
# what an aggregation that found nothing gave.
_EARLIER_CACHES = {
    # The first writer stored the whole getTestResults response.
    "aac11f45c": {
        "testRunId": "run-1",
        "testSetName": "set",
        "status": "COMPLETE",
        "filesCount": 1,
        "completedFiles": 1,
        "failedFiles": 0,
        "overallAccuracy": None,
        "averageConfidence": None,
        "totalCost": None,
        "costBreakdown": "{}",
        "usageBreakdown": "{}",
        "createdAt": "2025-10-10T00:00:00Z",
        "completedAt": None,
    },
    # The same, with similarity scores in place of accuracy and cost.
    "f742b5615": {
        "testRunId": "run-1",
        "testSetName": "set",
        "status": "COMPLETE",
        "filesCount": 1,
        "completedFiles": 1,
        "failedFiles": 0,
        "accuracySimilarity": None,
        "confidenceSimilarity": None,
        "baseline": {},
        "test": {},
        "createdAt": "2025-10-13T00:00:00Z",
        "completedAt": None,
    },
    # The aggregated metrics only, as every writer since has stored.
    "73cbed473": {
        "overallAccuracy": None,
        "averageConfidence": None,
        "accuracyBreakdown": {},
        "totalCost": 0,
        "costBreakdown": {},
        "usageBreakdown": {},
    },
}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("cache", "status"),
    [
        ("current", "COMPLETE"),
        *[(name, "COMPLETE") for name in _EARLIER_CACHES],
        ("empty", "EVALUATING"),
        ("none", "EVALUATING"),
    ],
)
def test_test_run_list_projection_lists_a_run_as_its_full_row_does(cache, status):
    """The projected row lists exactly as the full row does (#2364).

    ``testRunResult`` is projected down to a few small keys, so a cache holding
    none of them reads as no cache, and its run would show EVALUATING forever.
    """
    row = {
        "PK": "testrun#run-1",
        "SK": "metadata",
        "TestRunId": "run-1",
        "TestSetId": "set-1",
        "TestSetName": "set",
        "Status": "COMPLETE",
        "FilesCount": 1,
        "CompletedFiles": 1,
        "FailedFiles": 0,
        "CreatedAt": "2026-01-01T00:00:00Z",
        "CompletedAt": "2026-01-01T01:00:00Z",
        "Context": "nightly",
        "Purpose": "scoring",
        "ConfigVersion": "default",
        "ConfigRevision": 3,
        "TestSetVersion": "v2",
        "TestSetDraftVersion": 1,
        "_config_storage": "compressed",
        "_compressed_config": gzip.compress(b"{}"),
    }
    if cache == "current":
        row["testRunResult"] = _cache_the_current_writer_stores()
    elif cache == "empty":
        row["testRunResult"] = {}
    elif cache != "none":
        row["testRunResult"] = _EARLIER_CACHES[cache]

    projected = _project(row, index._TEST_RUN_LIST_PROJECTION)

    assert "_compressed_config" not in projected
    assert index._build_test_run_list([projected]) == index._build_test_run_list([row])
    assert index._build_test_run_list([projected])[0]["status"] == status


@pytest.mark.unit
def test_get_test_runs_clamps_max_items():
    """``getTestRuns`` accepts a caller-supplied ``maxItems`` and clamps it to
    the server's ceiling, so a huge value cannot ask for more than a Lambda
    response holds; 0 or negative becomes 1 (a zero-limit Query is a no-op that
    still burns an invocation). Omitted, or not a number, it is the ceiling.
    """
    fake_client = Mock()
    fake_client.query.return_value = {"Items": []}
    fake_client.scan.return_value = {"Items": []}
    ceiling = index._GET_TEST_RUNS_CEILING

    def first_query_limit(max_items):
        fake_client.query.reset_mock()
        index.get_test_runs(
            "2026-01-01T00:00:00Z", "2026-01-08T00:00:00Z", max_items=max_items
        )
        return fake_client.query.call_args_list[0].kwargs["Limit"]

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_list", fake_client),
    ):
        assert first_query_limit(ceiling * 10) == ceiling
        assert first_query_limit(0) == 1
        assert first_query_limit(-5) == 1
        assert first_query_limit(None) == ceiling
        assert first_query_limit("not-a-number") == ceiling
        assert first_query_limit(250) == 250


@pytest.mark.unit
def test_the_list_ceiling_is_five_thousand_runs():
    """The product decision behind the number (#2364); the UI's notice and its own
    copy of the value (``testRunsCeiling.ts``, pinned by a UI test) follow it."""
    assert index._GET_TEST_RUNS_CEILING == 5000


_TRACKING = "tracking"
_RUN_EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _created_at(n):
    return (_RUN_EPOCH + timedelta(minutes=n)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _run_row(n, *, indexed=True):
    """Run ``n``, created ``n`` minutes after ``_RUN_EPOCH``, with a cached result
    and a captured configuration the list must not read."""
    created = _created_at(n)
    row = {
        "PK": f"testrun#run-{n:05d}",
        "SK": "metadata",
        "TestRunId": f"run-{n:05d}",
        "TestSetName": "set",
        "Status": "COMPLETE",
        "FilesCount": 2,
        "CreatedAt": created,
        "testRunResult": {
            "overallAccuracy": Decimal("0.9"),
            "totalCost": Decimal("0.01"),
            "accuracyBreakdown": {"field": "x" * 2000},
        },
        "_compressed_config": gzip.compress(b"{}"),
    }
    if indexed:
        # What the test runner writes; a row stored before 0.5.1 has neither.
        row["ItemType"] = "testrun"
        row["InitialEventTime"] = created
    return row


class _Spy:
    """``ddb_list`` for a moto table, with knobs a real stack provides.

    ``page`` caps every Query page, as the 1 MB page limit does on a large
    index. ``unprocessed`` hands back the second half of each BatchGetItem's keys
    as unprocessed once, as throttling does. Records the calls, and how many
    BatchGetItem calls ran at once.
    """

    def __init__(self, client, *, page=None, unprocessed=False, hold=0.0):
        import threading

        self._client = client
        self._lock = threading.Lock()
        # ``tracking_table`` patches ``time.sleep`` for the whole process, so the
        # hold waits on an Event, which that patch does not reach (#2909).
        self._never_set = threading.Event()
        self._throttled = set()
        self.page = page
        self.unprocessed = unprocessed
        self.hold = hold
        self.queries = []
        self.scans = 0
        self.batches = []
        self.in_flight = 0
        self.most_in_flight = 0

    def query(self, **kwargs):
        if self.page:
            kwargs = {**kwargs, "Limit": min(kwargs.get("Limit", self.page), self.page)}
        self.queries.append(kwargs)
        return self._client.query(**kwargs)

    def scan(self, **kwargs):
        self.scans += 1
        return self._client.scan(**kwargs)

    def batch_get_item(self, RequestItems):
        ((table, request),) = RequestItems.items()
        keys = request["Keys"]
        with self._lock:
            self.batches.append(request)
            self.in_flight += 1
            self.most_in_flight = max(self.most_in_flight, self.in_flight)
            # Each key is handed back at most once, so the retry is served.
            throttle = self.unprocessed and not any(
                key["PK"]["S"] in self._throttled for key in keys
            )
            served = keys[: len(keys) // 2] if throttle and len(keys) > 1 else keys
            self._throttled.update(key["PK"]["S"] for key in keys[len(served) :])
        try:
            self._never_set.wait(self.hold)
            response = self._client.batch_get_item(
                RequestItems={table: {**request, "Keys": served}}
            )
            if len(served) < len(keys):
                response["UnprocessedKeys"] = {table: {"Keys": keys[len(served) :]}}
            return response
        finally:
            with self._lock:
                self.in_flight -= 1


@pytest.fixture
def tracking_table():
    """A moto tracking table with ``TypeDateIndex``; yields a put function."""
    import boto3
    from moto import mock_aws

    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName=_TRACKING,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"}
                for name in ("PK", "SK", "ItemType", "InitialEventTime")
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "TypeDateIndex",
                    "KeySchema": [
                        {"AttributeName": "ItemType", "KeyType": "HASH"},
                        {"AttributeName": "InitialEventTime", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "KEYS_ONLY"},
                }
            ],
        )
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(_TRACKING)

        def put(*rows):
            with table.batch_writer() as writer:
                for row in rows:
                    writer.put_item(Item=row)

        with (
            patch.dict(os.environ, {"TRACKING_TABLE": _TRACKING}),
            patch.object(index.time, "sleep"),
        ):
            put.client = client
            yield put


# How long a listing test lets ``getTestRuns`` run before its budget cuts the
# list short: far more than any runner needs, and finite, so a hung chunk still
# fails the test rather than holding the suite indefinitely.
_NO_BUDGET_SECONDS = 600.0


def _list(spy, start_minute, end_minute, max_items=None):
    """``getTestRuns`` over ``spy``, with its time budget out of the way.

    How much the budget lets through is the deadline tests' subject, not these
    tests'. Freezing ``time.monotonic`` is not enough on its own: the hydrate waits
    for its chunks with a real-time timeout of what the clock says is left, which
    under a frozen clock is the whole 12 s budget, so a starved runner still cut
    the list short (#2909). So the budget is raised as well, and the clock frozen
    so the key query's paging checks are deterministic too.
    """
    with (
        patch.object(index, "ddb_list", spy),
        patch.object(index, "_GET_TEST_RUNS_BUDGET_SECONDS", _NO_BUDGET_SECONDS),
        patch.object(index.time, "monotonic", lambda: 100.0),
    ):
        return index.get_test_runs(
            _created_at(start_minute), _created_at(end_minute), max_items=max_items
        )


@pytest.mark.unit
def test_get_test_runs_lists_every_run_in_the_range(tracking_table):
    """Past the old 100 cap: every run in the range, newest first, read in
    concurrent chunks of 100 that each retry their unprocessed keys, with the
    index read page by page (#2364). ``_list`` holds the time budget out of the
    way, because how much it lets through is the deadline tests' subject."""
    tracking_table(*[_run_row(n) for n in range(330)])
    spy = _Spy(tracking_table.client, page=70, unprocessed=True, hold=0.02)

    runs = _list(spy, 10, 319)

    assert [r["testRunId"] for r in runs] == [f"run-{n:05d}" for n in range(319, 9, -1)]
    assert len(spy.queries) >= 310 // 70, "the index must be read past its first page"
    assert all(len(b["Keys"]) <= 100 for b in spy.batches)
    assert 1 < spy.most_in_flight <= index._HYDRATE_WORKERS
    assert all(
        b["ProjectionExpression"]
        == index._TEST_RUN_LIST_PROJECTION["ProjectionExpression"]
        for b in spy.batches
    )
    assert spy.scans == 0


@pytest.mark.unit
def test_get_test_runs_keeps_the_newest_at_the_ceiling(tracking_table):
    """A range holding more runs than the ceiling lists the newest ones, and a
    caller's smaller ``maxItems`` the newest that many. ``_list`` holds the time
    budget out of the way, so the ceiling decides where the list ends."""
    tracking_table(*[_run_row(n) for n in range(260)])
    spy = _Spy(tracking_table.client, page=90)

    with patch.object(index, "_GET_TEST_RUNS_CEILING", 150):
        at_ceiling = _list(spy, 0, 259)
        asked_for_seven = _list(spy, 0, 259, max_items=7)

    assert [r["testRunId"] for r in at_ceiling] == [
        f"run-{n:05d}" for n in range(259, 109, -1)
    ]
    assert [r["testRunId"] for r in asked_for_seven] == [
        f"run-{n:05d}" for n in range(259, 252, -1)
    ]


@pytest.mark.unit
def test_hydrate_returns_rows_newest_first_whatever_order_chunks_finish():
    """BatchGetItem answers in no particular order and the chunks finish in any
    order; the rows still come back in the order of the keys."""
    import threading
    import time as _time

    keys = [
        {"PK": {"S": f"testrun#run-{n:04d}"}, "SK": {"S": "metadata"}}
        for n in range(950, 0, -1)
    ]
    first_chunk_done = threading.Event()
    lock = threading.Lock()
    calls = []

    def batch_get_item(RequestItems):
        ((table, request),) = RequestItems.items()
        chunk = request["Keys"]
        with lock:
            calls.append(len(chunk))
        if chunk[0] is keys[0]:
            # The newest chunk finishes last.
            first_chunk_done.wait(0.2)
            _time.sleep(0.05)
        rows = [{"PK": key["PK"], "SK": key["SK"]} for key in reversed(chunk)]
        if chunk[-1] is keys[-1]:
            first_chunk_done.set()
        return {"Responses": {table: rows}, "UnprocessedKeys": {}}

    fake_client = Mock()
    # A plain function, not a Mock side effect: it is called from several threads.
    fake_client.batch_get_item = batch_get_item
    with patch.object(index, "ddb_list", fake_client):
        rows = index._hydrate_test_runs(keys, "T")

    assert [row["PK"] for row in rows] == [key["PK"]["S"] for key in keys]
    assert sorted(calls) == [50] + [100] * 9


@pytest.mark.unit
def test_an_empty_range_on_an_indexed_stack_does_not_scan(tracking_table):
    """The ordinary empty range: the index holds runs, none in this range. It
    used to scan the whole table, full rows included."""
    tracking_table(*[_run_row(n) for n in range(5)])
    spy = _Spy(tracking_table.client)

    assert _list(spy, 100, 200) == []
    assert spy.scans == 0
    assert len(spy.queries) == 2, "the range, then one probe of the partition"
    assert spy.queries[1]["Limit"] == 1


@pytest.mark.unit
def test_runs_the_index_does_not_hold_yet_are_listed_by_a_scan(tracking_table):
    """Right after an upgrade from before 0.5.1 the backfill may not have given
    any run ``ItemType``; the index then holds none, and the scan lists them,
    newest first, projected and held to the ceiling."""
    tracking_table(*[_run_row(n, indexed=False) for n in range(6)])
    spy = _Spy(tracking_table.client)

    with patch.object(index, "_GET_TEST_RUNS_CEILING", 4):
        runs = _list(spy, 1, 5)

    assert [r["testRunId"] for r in runs] == [f"run-{n:05d}" for n in (5, 4, 3, 2)]
    assert spy.scans == 1


@pytest.mark.unit
def test_the_fallback_scan_reads_only_the_list_fields():
    fake_client = Mock()
    fake_client.query.return_value = {"Items": []}
    fake_client.scan.return_value = {"Items": []}
    with patch.object(index, "ddb_list", fake_client):
        index._query_test_runs_from_gsi("T", "a", "b", 10)

    request = fake_client.scan.call_args.kwargs
    projection = index._TEST_RUN_LIST_PROJECTION
    assert request["ProjectionExpression"] == projection["ProjectionExpression"]
    assert request["ExpressionAttributeNames"] == projection["ExpressionAttributeNames"]
    # Every placeholder the filter names is one the projection defines.
    used = set(re.findall(r"#\w+", request["FilterExpression"]))
    assert used <= set(projection["ExpressionAttributeNames"])


def _client_error(code, message):
    from botocore.exceptions import ClientError

    return ClientError({"Error": {"Code": code, "Message": message}}, "Query")


@pytest.mark.unit
@pytest.mark.parametrize(
    "message",
    [
        "Cannot read from backfilling global secondary index: TypeDateIndex",
        "The table does not have the specified index: TypeDateIndex",
    ],
)
def test_an_index_still_being_built_is_listed_by_a_scan(message):
    fake_client = Mock()
    fake_client.query.side_effect = _client_error("ValidationException", message)
    fake_client.scan.return_value = {
        "Items": [{"PK": {"S": "testrun#a"}, "TestRunId": {"S": "a"}}]
    }
    with patch.object(index, "ddb_list", fake_client):
        items = index._query_test_runs_from_gsi("T", "a", "b", 10)

    assert [item["TestRunId"] for item in items] == ["a"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "error",
    [
        _client_error("ValidationException", "Invalid KeyConditionExpression"),
        _client_error("AccessDeniedException", "not authorized"),
        ValueError("a bug, not DynamoDB"),
    ],
)
def test_other_index_errors_are_not_hidden_behind_a_scan(error):
    """A bad request is an error to report, not a reason to read the whole
    table."""
    fake_client = Mock()
    fake_client.query.side_effect = error
    with patch.object(index, "ddb_list", fake_client), pytest.raises(type(error)):
        index._query_test_runs_from_gsi("T", "a", "b", 10)
    fake_client.scan.assert_not_called()


def _transient_errors():
    from botocore.exceptions import EndpointConnectionError, ReadTimeoutError

    return [
        _client_error("ProvisionedThroughputExceededException", "Rate exceeded"),
        _client_error("ThrottlingException", "Rate exceeded"),
        _client_error("InternalServerError", "Internal server error"),
        ReadTimeoutError(endpoint_url="https://dynamodb"),
        EndpointConnectionError(endpoint_url="https://dynamodb"),
    ]


@pytest.mark.unit
@pytest.mark.parametrize("error", _transient_errors())
def test_a_transient_error_on_the_first_key_page_is_listed_by_a_scan(error):
    """Before the key query had its own client, any failure fell through to the
    scan; a throttle or a timeout on the first page must not fail the list,
    which is #2364's symptom."""
    fake_client = Mock()
    fake_client.query.side_effect = error
    fake_client.scan.return_value = {
        "Items": [{"PK": {"S": "testrun#a"}, "TestRunId": {"S": "a"}}]
    }
    incomplete = []
    with patch.object(index, "ddb_list", fake_client):
        items = index._query_test_runs_from_gsi(
            "T", "a", "b", 10, incomplete=incomplete
        )
    assert [item["TestRunId"] for item in items] == ["a"]
    assert incomplete == [], "a scan that read the whole table is complete"


@pytest.mark.unit
def test_a_transient_error_with_no_time_left_to_scan_marks_the_list():
    fake_client = Mock()
    fake_client.query.side_effect = _client_error("ThrottlingException", "Rate")
    incomplete = []
    with patch.object(index, "ddb_list", fake_client):
        items = index._query_test_runs_from_gsi("T", "a", "b", 10, 0, incomplete)
    assert items == []
    assert incomplete
    fake_client.scan.assert_not_called()


@pytest.mark.unit
def test_a_scan_after_a_transient_error_that_runs_out_of_time_is_incomplete():
    """The fallback spends the same deadline, and a list it cuts short says so."""
    clock = {"now": 1000.0}

    def scan(**_kwargs):
        clock["now"] += index._GET_TEST_RUNS_BUDGET_SECONDS
        return {
            "Items": [
                {
                    "PK": {"S": "testrun#a"},
                    "SK": {"S": "metadata"},
                    "TestRunId": {"S": "a"},
                }
            ],
            "LastEvaluatedKey": {"PK": {"S": "doc#x"}, "SK": {"S": "none"}},
        }

    fake_client = Mock()
    fake_client.query.side_effect = _client_error("ThrottlingException", "Rate")
    fake_client.scan = scan
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "monotonic", lambda: clock["now"]),
    ):
        runs = index.get_test_runs("a", "b")
    assert [r["testRunId"] for r in runs] == ["a"]
    assert runs[0]["listIncomplete"] is True


@pytest.mark.unit
@pytest.mark.parametrize("error", _transient_errors())
def test_a_transient_error_probing_the_index_is_listed_by_a_scan(error):
    """An empty range costs one probe of the index; a throttle or a timeout on
    it must not fail the request, so the scan answers, and the list says it may
    be partial."""
    fake_client = Mock()
    fake_client.query.side_effect = [{"Items": []}, error]
    fake_client.scan.return_value = {
        "Items": [{"PK": {"S": "testrun#a"}, "TestRunId": {"S": "a"}}]
    }
    incomplete = []
    with patch.object(index, "ddb_list", fake_client):
        items = index._query_test_runs_from_gsi(
            "T", "a", "b", 10, incomplete=incomplete
        )
    assert [item["TestRunId"] for item in items] == ["a"]
    assert fake_client.query.call_count == 2
    assert incomplete


@pytest.mark.unit
def test_a_bad_request_probing_the_index_is_raised():
    error = _client_error("ValidationException", "Invalid KeyConditionExpression")
    fake_client = Mock()
    fake_client.query.side_effect = [{"Items": []}, error]
    with patch.object(index, "ddb_list", fake_client), pytest.raises(type(error)):
        index._query_test_runs_from_gsi("T", "a", "b", 10)
    fake_client.scan.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize("error", _transient_errors())
def test_a_transient_error_on_a_later_key_page_keeps_the_keys_found(error):
    page = {
        "Items": [{"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}}],
        "LastEvaluatedKey": {"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}},
    }
    fake_client = Mock()
    fake_client.query.side_effect = [page, error]
    incomplete = []
    with patch.object(index, "ddb_list", fake_client):
        keys = index._query_test_run_keys("T", "a", "b", 10, incomplete=incomplete)
    assert [key["PK"]["S"] for key in keys] == ["testrun#a"]
    assert incomplete
    fake_client.scan.assert_not_called()


@pytest.mark.unit
def test_the_fallback_scan_stops_at_its_time_budget():
    """A scan of a large table must not outlive the dispatcher's 20 s and keep
    reading after the caller has gone."""
    clock = {"now": 100.0}

    def scan(**_kwargs):
        clock["now"] += 1.0
        return {
            "Items": [],
            "LastEvaluatedKey": {"PK": {"S": "doc#x"}, "SK": {"S": "none"}},
        }

    fake_client = Mock()
    fake_client.scan = scan
    incomplete = []
    deadline = 100.0 + index._LIST_CALL_SECONDS + 0.5
    with (
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "monotonic", lambda: clock["now"]),
    ):
        rows = index._scan_test_runs("T", "a", "b", 10, deadline, incomplete)
    assert rows == []
    assert clock["now"] == 101.0, "one page fitted before the deadline, not two"
    assert incomplete, "a scan that stopped early must say so"


@pytest.mark.unit
def test_the_key_query_stops_paging_at_the_deadline():
    """A slow index is read only until the deadline; the keys found by then are
    listed rather than the whole request failing at the dispatcher."""
    fake_client = Mock()
    fake_client.query.return_value = {
        "Items": [{"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}}],
        "LastEvaluatedKey": {"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}},
    }
    with patch.object(index, "ddb_list", fake_client):
        keys = index._query_test_run_keys("T", "a", "b", 10, deadline=0)
    assert len(keys) == 1
    assert fake_client.query.call_count == 1


@pytest.mark.unit
def test_the_key_query_leaves_the_hydrate_its_reserve():
    """Paging stops ``_HYDRATE_RESERVE_SECONDS`` before the deadline, so the
    rows of the keys found can still be read."""
    page = {
        "Items": [{"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}}],
        "LastEvaluatedKey": {"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}},
    }
    fake_client = Mock()
    fake_client.query.return_value = page
    reserve = index._HYDRATE_RESERVE_SECONDS
    with (
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "monotonic", lambda: 100.0 - reserve),
    ):
        keys = index._query_test_run_keys("T", "a", "b", 10, deadline=100.0)
    assert len(keys) == 1
    assert fake_client.query.call_count == 1


@pytest.mark.unit
def test_a_key_query_that_spent_the_budget_still_lists_its_runs():
    """A key query that returns after the deadline must not leave the hydrate a
    zero timeout: the runs it found are listed, not an empty list."""
    import time as _time

    keys = [{"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}}]

    def batch_get_item(**_kwargs):
        # Not instant, so a zero timeout would leave it out.
        _time.sleep(0.2)
        return {
            "Responses": {"T": [{"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}}]},
            "UnprocessedKeys": {},
        }

    fake_client = Mock()
    fake_client.batch_get_item = batch_get_item
    with patch.object(index, "ddb_list", fake_client):
        rows = index._hydrate_test_runs(keys, "T", deadline=0)
    assert [row["PK"] for row in rows] == ["testrun#a"]


@pytest.mark.unit
def test_get_test_runs_spends_one_budget_across_its_steps():
    """The hydrate gets what the key query left of the budget, not a fresh
    allowance of its own, so a slow key query cannot push the list past the
    dispatcher's 20 s."""
    clock = {"now": 1000.0}
    seen = {}

    def slow_keys(table_name, start_iso, end_iso, max_items, deadline, incomplete):
        seen["keys_deadline"] = deadline
        clock["now"] += 9.0
        return [{"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}}]

    def hydrate(keys, table_name, deadline, incomplete):
        seen["hydrate_remaining"] = deadline - clock["now"]
        return []

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index.time, "monotonic", lambda: clock["now"]),
        patch.object(index, "_query_test_run_keys", slow_keys),
        patch.object(index, "_hydrate_test_runs", hydrate),
    ):
        index.get_test_runs("a", "b")

    budget = index._GET_TEST_RUNS_BUDGET_SECONDS
    assert seen["keys_deadline"] == 1000.0 + budget
    assert seen["hydrate_remaining"] == pytest.approx(budget - 9.0)
    assert budget + index._HYDRATE_FLOOR_SECONDS < 20, (
        "the budget and the hydrate's floor must sit under the dispatcher's 20 s"
    )


@pytest.mark.unit
def test_get_test_runs_worst_case_fits_under_the_dispatcher():
    """A DynamoDB call in flight is not interrupted, so the budget has to hold
    with the slowest call ``ddb_list`` can make: every attempt at its connect and
    read timeouts plus the backoff between them. The first key page is issued
    regardless, the hydrate waits at least its floor after it, and every other
    call is issued only when it returns by the deadline; what is left under the
    dispatcher's 20 s starts the Lambda, scopes the caller and serialises the
    list."""
    dispatcher_seconds = 20
    headroom_seconds = 5
    call = index._LIST_CALL_SECONDS
    assert (
        call
        == index._LIST_ATTEMPTS
        * (index._LIST_CONNECT_TIMEOUT_SECONDS + index._LIST_READ_TIMEOUT_SECONDS)
        + (index._LIST_ATTEMPTS - 1) * index._LIST_RETRY_BACKOFF_SECONDS
    )
    budget = index._GET_TEST_RUNS_BUDGET_SECONDS
    worst = max(budget, call + index._HYDRATE_FLOOR_SECONDS)
    assert worst + headroom_seconds <= dispatcher_seconds
    # A second key page can still be issued in an ordinary request.
    assert call < budget - index._HYDRATE_RESERVE_SECONDS


@pytest.mark.unit
def test_the_key_query_does_not_issue_a_page_that_cannot_return_in_time():
    """A page is issued only if a whole call can still return before the
    deadline: checking the clock only after a page came back would let one issued
    just inside the reserve push the hydrate past the dispatcher's 20 s."""
    page = {
        "Items": [{"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}}],
        "LastEvaluatedKey": {"PK": {"S": "testrun#a"}, "SK": {"S": "metadata"}},
    }
    fake_client = Mock()
    fake_client.query.return_value = page
    deadline = 100.0
    # Before the reserve, but too late for a whole call to return before it.
    now = deadline - index._HYDRATE_RESERVE_SECONDS - index._LIST_CALL_SECONDS + 0.5
    incomplete = []
    with (
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "monotonic", lambda: now),
    ):
        keys = index._query_test_run_keys("T", "a", "b", 10, deadline, incomplete)
    assert len(keys) == 1
    assert fake_client.query.call_count == 1
    assert incomplete


@pytest.mark.unit
def test_the_index_is_not_probed_after_the_budget():
    fake_client = Mock()
    fake_client.query.return_value = {"Items": []}
    clock = {"now": 100.0}

    def query(**_kwargs):
        clock["now"] += index._GET_TEST_RUNS_BUDGET_SECONDS
        return {"Items": []}

    fake_client.query = Mock(side_effect=query)
    with (
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "monotonic", lambda: clock["now"]),
    ):
        assert index._query_test_runs_from_gsi("T", "a", "b", 10, 100.0 + 12) == []
    assert fake_client.query.call_count == 1
    fake_client.scan.assert_not_called()


def _key_page(*names, more=False):
    page = {
        "Items": [
            {"PK": {"S": f"testrun#{name}"}, "SK": {"S": "metadata"}} for name in names
        ]
    }
    if more:
        page["LastEvaluatedKey"] = page["Items"][-1]
    return page


def _rows_for(request_items):
    ((table, request),) = request_items.items()
    rows = [
        {
            "PK": key["PK"],
            "SK": key["SK"],
            "TestRunId": {"S": key["PK"]["S"].split("#", 1)[1]},
        }
        for key in request["Keys"]
    ]
    return {"Responses": {table: rows}, "UnprocessedKeys": {}}


@pytest.mark.unit
def test_a_complete_list_says_it_is_complete():
    fake_client = Mock()
    fake_client.query.return_value = _key_page("a", "b")
    fake_client.batch_get_item = lambda RequestItems: _rows_for(RequestItems)
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_list", fake_client),
    ):
        runs = index.get_test_runs("a", "b")
    assert [r["testRunId"] for r in runs] == ["a", "b"]
    assert [r["listIncomplete"] for r in runs] == [False, False]


@pytest.mark.unit
def test_a_list_cut_short_by_the_budget_says_so():
    """The key query stopped with older runs unread: the runs it did list
    carry ``listIncomplete`` so the UI does not present them as the range."""
    clock = {"now": 1000.0}

    def query(**_kwargs):
        clock["now"] += index._GET_TEST_RUNS_BUDGET_SECONDS
        return _key_page("a", more=True)

    fake_client = Mock()
    fake_client.query = Mock(side_effect=query)
    fake_client.batch_get_item = lambda RequestItems: _rows_for(RequestItems)
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "monotonic", lambda: clock["now"]),
    ):
        runs = index.get_test_runs("a", "b")
    assert [r["testRunId"] for r in runs] == ["a"]
    assert runs[0]["listIncomplete"] is True


@pytest.mark.unit
def test_a_list_missing_a_chunk_says_so():
    """A chunk whose BatchGetItem failed leaves a slice out of the middle of the
    range; the rest of the list says it is incomplete."""
    keys = [f"run-{n:03d}" for n in range(150)]

    def batch_get_item(RequestItems):
        ((_, request),) = RequestItems.items()
        if request["Keys"][0]["PK"]["S"] == "testrun#run-000":
            raise RuntimeError("read timeout")
        return _rows_for(RequestItems)

    fake_client = Mock()
    fake_client.query.return_value = _key_page(*keys)
    fake_client.batch_get_item = batch_get_item
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "T"}),
        patch.object(index, "ddb_list", fake_client),
    ):
        runs = index.get_test_runs("a", "b")
    assert len(runs) == 50
    assert all(r["listIncomplete"] is True for r in runs)


@pytest.mark.unit
def test_a_list_missing_unprocessed_keys_says_so():
    def batch_get_item(RequestItems):
        ((table, request),) = RequestItems.items()
        return {
            "Responses": {table: []},
            "UnprocessedKeys": {table: {"Keys": request["Keys"]}},
        }

    fake_client = Mock()
    fake_client.batch_get_item = batch_get_item
    incomplete = []
    keys = _key_page("a")["Items"]
    with (
        patch.object(index, "ddb_list", fake_client),
        patch.object(index.time, "sleep", lambda _s: None),
    ):
        assert index._batch_get_test_run_items(keys, "T", incomplete) == []
    assert incomplete


@pytest.mark.unit
def test_a_hydrate_that_runs_out_of_time_says_so():
    import threading

    release = threading.Event()

    def batch_get_item(RequestItems):
        release.wait(2)
        return _rows_for(RequestItems)

    fake_client = Mock()
    fake_client.batch_get_item = batch_get_item
    incomplete = []
    try:
        with (
            patch.object(index, "ddb_list", fake_client),
            patch.object(index, "_HYDRATE_FLOOR_SECONDS", 0.05),
        ):
            rows = index._hydrate_test_runs(
                _key_page("a")["Items"], "T", deadline=0, incomplete=incomplete
            )
    finally:
        release.set()
    assert rows == []
    assert incomplete


# Lambda's limit on a synchronous response, which both hops of getTestRuns are:
# the resolver's answer to the dispatcher, and the dispatcher's to API Gateway.
_LAMBDA_RESPONSE_LIMIT = 6 * 1024 * 1024


@pytest.mark.unit
def test_get_test_runs_at_the_ceiling_fits_a_lambda_response():
    """5,000 runs at the largest listed row stay well under 6 MB on both hops.

    Every field at the longest the API accepts: a 500-character context (the
    test runner's limit), test set and profile names of 50 (theirs), the run id
    those make, five-digit counts and the longest status. The dispatcher's hop is
    the larger, since it carries the list again as an escaped JSON string; it is
    measured with the dispatcher's own response builder. Non-ASCII text is
    escaped to six bytes a character, so 5,000 long non-Latin contexts in one
    range would not fit; contexts are short labels in practice.
    """
    from idp_common.api_adapter import _http_response

    name = "N" * 50
    row = {
        "PK": f"testrun#{name}-20261231-235959",
        "SK": "metadata",
        "TestRunId": f"{name}-20261231-235959",
        "TestSetId": name.lower(),
        "TestSetName": name,
        "Status": "PARTIAL_COMPLETE",
        "FilesCount": Decimal(99999),
        "CompletedFiles": Decimal(99999),
        "FailedFiles": Decimal(99999),
        "CreatedAt": "2026-12-31T23:59:59.999999Z",
        "CompletedAt": "2026-12-31T23:59:59.999999Z",
        "Context": "c" * 500,
        "Purpose": "scoring",
        "ConfigVersion": "v" * 50,
        "ConfigRevision": Decimal(99999),
        "TestSetVersion": Decimal(99999),
        "TestSetDraftVersion": Decimal(99999),
        "testRunResult": {
            "overallAccuracy": Decimal("0.123456789"),
            "totalCost": Decimal("12345.6789"),
            "accuracyBreakdown": {"field": "x" * 300_000},
        },
        "_compressed_config": gzip.compress(b"{}" * 1000),
    }
    projected = _project(row, index._TEST_RUN_LIST_PROJECTION)
    runs = index._build_test_run_list([projected] * index._GET_TEST_RUNS_CEILING)

    resolver_answer = len(json.dumps(runs, cls=index.DecimalEncoder).encode())
    dispatcher_answer = len(json.dumps(_http_response(200, runs)).encode())

    assert len(runs) == 5000
    assert resolver_answer < dispatcher_answer
    assert dispatcher_answer <= 0.95 * _LAMBDA_RESPONSE_LIMIT, (
        f"{dispatcher_answer / 2**20:.2f} MiB at {len(runs)} runs; the limit is "
        f"{_LAMBDA_RESPONSE_LIMIT / 2**20:.0f} MiB"
    )


@pytest.mark.unit
def test_load_sample_attribute_methods_swallows_read_timeout():
    """The panel is a UI nicety — it must NOT fault compare_test_runs on
    a transient S3 hiccup. ``botocore.exceptions.ReadTimeoutError`` is a
    subclass of ``BotoCoreError``, NOT ``ClientError``, so an earlier
    ``except (ClientError, ValueError, KeyError)`` let timeouts escape.
    Broadened to ``except Exception`` — pin the contract here.
    """
    from botocore.exceptions import ReadTimeoutError

    fake_s3 = Mock()
    fake_s3.get_object.side_effect = ReadTimeoutError(endpoint_url="http://x")
    with (
        patch.dict(os.environ, {"OUTPUT_BUCKET": "b", "TRACKING_TABLE": "T"}),
        patch.object(index, "s3_bounded", fake_s3),
        patch.object(
            index, "_iter_completed_doc_keys", return_value=iter(["runid/doc1.pdf"])
        ),
    ):
        # Must return {} rather than propagating ReadTimeoutError.
        assert index._load_sample_attribute_methods("runid") == {}


@pytest.mark.unit
def test_load_sample_attribute_methods_uses_document_class_key():
    """Diff key is ``{document_class}.{attribute_name}`` — NOT
    ``{section_id}.{attribute_name}`` (positional; false drift across
    differently-sectioned docs) and NOT the bare attribute name (collides
    across classes in a multi-class packet, hiding real cross-class
    differences). Same-class sections share a schema and legitimately
    collapse; different-class sections stay distinct.
    """
    fake_s3 = Mock()

    class _Body:
        # Real botocore StreamingBody has ``.close()``; the resolver now
        # calls it explicitly to release the urllib3 connection promptly
        # under the parallel fanout in ``compare_test_runs``.
        def close(self):
            pass

        def read(self):
            return json.dumps(
                {
                    "section_results": [
                        {
                            "section_id": "2",
                            "document_class": "Invoice",
                            "attributes": [
                                {
                                    "name": "Amount",
                                    "comparator_type": "NumericComparator",
                                    "evaluation_threshold": 0.95,
                                    "inference_source": "auto-inferred",
                                    "inference_why": ["name-token"],
                                }
                            ],
                        },
                        # Different class, same-named attribute — MUST stay
                        # distinct in the diff (different schemas can carry
                        # different comparators).
                        {
                            "section_id": "3",
                            "document_class": "Receipt",
                            "attributes": [
                                {
                                    "name": "Amount",
                                    "comparator_type": "NumericComparator",
                                    "evaluation_threshold": 0.99,
                                    "inference_source": "configured",
                                    "inference_why": None,
                                }
                            ],
                        },
                    ]
                }
            ).encode()

    fake_s3.get_object.return_value = {"Body": _Body()}
    with (
        patch.dict(os.environ, {"OUTPUT_BUCKET": "b", "TRACKING_TABLE": "T"}),
        patch.object(index, "s3_bounded", fake_s3),
        patch.object(
            index, "_iter_completed_doc_keys", return_value=iter(["runid/doc.pdf"])
        ),
    ):
        methods = index._load_sample_attribute_methods("runid")
    # Two entries — one per class — NOT one entry with the last-write
    # winning. If this collapses to a single ``Amount`` key, the diff
    # can't tell that ``Invoice.Amount`` and ``Receipt.Amount`` diverge.
    assert set(methods.keys()) == {"Invoice.Amount", "Receipt.Amount"}
    assert methods["Invoice.Amount"]["source"] == "auto-inferred"
    assert methods["Receipt.Amount"]["source"] == "configured"


@pytest.mark.unit
def test_build_config_comparison():
    """Test configuration comparison"""
    configs = {
        "run-1": {"model": "claude-3", "temperature": 0.1},
        "run-2": {"model": "claude-4", "temperature": 0.2},
    }

    all_keys = set()
    for config in configs.values():
        all_keys.update(config.keys())

    config_diff = [
        {
            "setting": key,
            "values": {k: str(v.get(key, "N/A")) for k, v in configs.items()},
        }
        for key in all_keys
    ]

    assert len(config_diff) == 2
    assert "model" in [item["setting"] for item in config_diff]
    assert "temperature" in [item["setting"] for item in config_diff]


@pytest.mark.unit
def test_comparing_a_pre_0_9_run_with_a_current_one_lines_up_classification():
    """A run captured before the 0.9 format holds flat ``classification`` keys.

    Compared raw against a run captured in the nested shape, every classification
    setting showed as ``<missing>`` on one side. ``_get_test_run_config`` migrates
    the stored body on read, so identical settings compare equal and only a real
    difference is reported.
    """
    flat = {
        "config_format_version": "0.8",
        "classification": {"model": "m1", "temperature": Decimal("0")},
    }
    nested = {
        "config_format_version": "0.9",
        "classification": {
            "combined": {"llm": {"model": "m2", "temperature": 0}},
            "split_then_classify": {
                "splitting": {"llm": {"model": "m1", "temperature": 0}},
                "section_classification": {"llm": {"model": "m1", "temperature": 0}},
            },
        },
    }
    items = {
        "testrun#old": {"Config": {"Config": flat}},
        "testrun#new": {"Config": {"Config": nested}},
    }
    mock_table = Mock()
    mock_table.get_item.side_effect = lambda Key: {"Item": items[Key["PK"]]}

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
    ):
        configs = [
            {"testRunId": run, "config": index._get_test_run_config(run)}
            for run in ("old", "new")
        ]

    differences = index._build_config_comparison(configs)

    assert differences == [
        {
            "setting": "classification.combined.llm.model",
            "values": {"old": "m1", "new": "m2"},
        }
    ]
    # The stored body is not rewritten.
    assert flat["classification"] == {"model": "m1", "temperature": Decimal("0")}


@pytest.mark.unit
def test_get_test_results_missing_metrics_returns_partial_not_raises():
    """When processing reached a terminal state but the evaluation aggregation
    never cached testRunResult (timed out / failed silently on a large run),
    get_test_results returns a structured partial TestRun instead of raising an
    opaque ValueError that leaves the UI spinning on "Loading..." (issue #358)."""
    test_run_id = "TEST-SET-ID"
    metadata = {
        "PK": f"testrun#{test_run_id}",
        "SK": "metadata",
        # Already terminal, so the status-refresh branch is skipped and we fall
        # straight through to the "no cached metrics" else branch.
        "Status": "COMPLETE",
        "TestSetId": "set-1",
        "TestSetName": "big-classification-set",
        "FilesCount": 3463,
        "CompletedFiles": 3460,
        "FailedFiles": 3,
        "CreatedAt": "2025-01-01T00:00:00Z",
        "Context": "ctx",
        "ConfigVersion": "v7",
        # No "testRunResult" key -> aggregation hasn't written metrics yet.
    }

    mock_table = Mock()
    mock_table.get_item.return_value = {"Item": metadata}

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
    ):
        result = index.get_test_results(test_run_id)

    assert result["testRunId"] == test_run_id
    # Reports the true terminal status rather than fabricating one.
    assert result["status"] == "COMPLETE"
    assert result["filesCount"] == 3463
    assert result["completedFiles"] == 3460
    assert result["failedFiles"] == 3
    assert result["testSetId"] == "set-1"
    assert result["configVersion"] == "v7"
    # Metric fields are absent (not yet computed) but must not be required.
    assert "overallAccuracy" not in result or result["overallAccuracy"] is None


@pytest.mark.unit
@pytest.mark.parametrize("include_config", [True, False])
def test_a_run_without_cached_metrics_returns_its_configuration_when_asked(
    include_config,
):
    """A run whose metrics are not aggregated yet still captured its configuration
    when it started, so the results page's Config export reads it as it does for
    a run with cached metrics. Without it the page told the user the run had no
    configuration."""
    metadata = {
        "PK": "testrun#run-1",
        "SK": "metadata",
        "Status": "COMPLETE",
        "Config": {"Config": {"classes": [{"$id": "W2"}]}},
    }
    table = Mock()
    table.get_item.return_value = {"Item": metadata}
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=table),
        patch.object(index, "_queue_cache_update"),
    ):
        result = index.get_test_results("run-1", include_config=include_config)

    assert "overallAccuracy" not in result
    if include_config:
        assert result["config"]["Config"]["classes"] == [{"$id": "W2"}]
    else:
        assert "config" not in result


def _stale_cache_metadata(test_run_id, cached_metrics, status="COMPLETE"):
    """Terminal test run whose testRunResult is present but may be stale."""
    return {
        "PK": f"testrun#{test_run_id}",
        "SK": "metadata",
        "Status": status,
        "TestSetId": "set-1",
        "TestSetName": "lending-test",
        "FilesCount": 10,
        "CompletedFiles": 10,
        "FailedFiles": 0,
        "CreatedAt": "2025-01-01T00:00:00Z",
        "testRunResult": cached_metrics,
    }


# A cache written before gradedPacketMetrics existed: every key the guard knew
# about at the time is present, so this is the exact shape of every historical
# test run's cache.
_PRE_GRADED_CACHE = {
    "overallAccuracy": 0.85,
    "weightedOverallScores": {"doc1.pdf": 0.9},
    "averageConfidence": 0.77,
    "accuracyBreakdown": {"precision": 0.9},
    "confusionMatrix": {"tp": 5},
    "fieldMetrics": {"Name": {"accuracy": 1.0}},
    "splitClassificationMetrics": {"page_level_accuracy": 0.9},
    "totalCost": 1.23,
    "costBreakdown": {},
}


@pytest.mark.unit
def test_stale_cache_serves_cached_metrics_and_queues_reaggregation():
    """A cache missing a key added by a later release must still resolve.

    The staleness check is a presence check, so every run cached before a new
    key landed trips it exactly once. If that path returned nothing,
    getTestRun would resolve to null — the UI renders "No test results found"
    and compareTestRuns silently drops the run — permanently, since nothing
    else re-enqueues a cache update for a run whose testRunResult exists.
    So: serve what we have, and recompute asynchronously.
    """
    test_run_id = "run-pre-graded"
    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": _stale_cache_metadata(test_run_id, _PRE_GRADED_CACHE)
    }
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        result = index.get_test_results(test_run_id)

    # The regression this pins: must not be None.
    assert result is not None
    assert result["testRunId"] == test_run_id
    # Metrics that WERE cached are still served, not discarded.
    assert result["overallAccuracy"] == 0.85
    assert result["splitClassificationMetrics"] == {"page_level_accuracy": 0.9}
    assert result["fieldMetrics"] == {"Name": {"accuracy": 1.0}}
    # The key the old cache lacks degrades to the "no data" shape the UI
    # already treats as "hide this panel".
    assert result["gradedPacketMetrics"] == {}
    # And a re-aggregation was queued so the next view has real values.
    mock_sqs.send_message.assert_called_once()
    queued_body = json.loads(mock_sqs.send_message.call_args.kwargs["MessageBody"])
    assert queued_body == {"testRunId": test_run_id}


@pytest.mark.unit
def test_fresh_cache_does_not_requeue_when_graded_metrics_legitimately_empty():
    """Convergence guard: no infinite re-aggregation loop.

    handle_cache_update_request always writes gradedPacketMetrics (defaulting
    to {}), so a run whose aggregation legitimately produces no graded metrics
    — single-section docs, or no gt/pred page overlap — must satisfy the
    presence check after one pass and never be re-queued again.
    """
    test_run_id = "run-post-graded-empty"
    # A "fresh" post-release cache: adds every key the guard now checks for
    # (gradedPacketMetrics + excludedDocumentCount + classificationErrors as of
    # this release). Add the new key here whenever one joins metrics_to_cache,
    # otherwise this test fails for the right reason — the guard would re-queue
    # a cache that is in fact complete.
    fresh_cache = dict(
        _PRE_GRADED_CACHE,
        gradedPacketMetrics={},
        excludedDocumentCount=0,
        classificationErrors={},
    )
    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": _stale_cache_metadata(test_run_id, fresh_cache)
    }
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        result = index.get_test_results(test_run_id)

    assert result is not None
    assert result["gradedPacketMetrics"] == {}
    mock_sqs.send_message.assert_not_called()


@pytest.mark.unit
def test_stale_cache_still_resolves_when_queueing_fails():
    """Re-aggregation is best-effort — a broken/unconfigured queue must not
    turn a readable (if stale) result into a failed query."""
    test_run_id = "run-no-queue"
    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": _stale_cache_metadata(test_run_id, _PRE_GRADED_CACHE)
    }
    mock_sqs = Mock()
    mock_sqs.send_message.side_effect = Exception("queue unavailable")

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        result = index.get_test_results(test_run_id)

    assert result is not None
    assert result["overallAccuracy"] == 0.85


@pytest.mark.unit
def test_handler_field_routing():
    """Test GraphQL field routing"""

    def handler(event, context):
        field_name = event["info"]["fieldName"]

        if field_name == "getTestResults":
            return {"testRunId": event["arguments"]["testRunId"]}
        elif field_name == "getTestRuns":
            return [{"testRunId": "run-1"}]
        elif field_name == "compareTestRuns":
            return {"metrics": []}

        raise ValueError(f"Unknown field: {field_name}")

    # Test getTestResults
    event1 = {
        "info": {"fieldName": "getTestResults"},
        "arguments": {"testRunId": "test-123"},
    }
    result1 = handler(event1, {})
    assert result1["testRunId"] == "test-123"  # type: ignore[index]

    # Test getTestRuns
    event2 = {"info": {"fieldName": "getTestRuns"}, "arguments": {}}
    result2 = handler(event2, {})
    assert len(result2) == 1

    # Test unknown field
    event3 = {"info": {"fieldName": "unknownField"}, "arguments": {}}
    with pytest.raises(ValueError, match="Unknown field"):
        handler(event3, {})


# ---------------------------------------------------------------------------
# Issue #619: a test set name containing characters outside the SQL *identifier*
# allow-list (spaces, parentheses, quotes) made the Athena helpers raise, which
# threw away a perfectly good Stickler aggregation, cached nothing, and left the
# run permanently reporting EVALUATING with every file processed.
# ---------------------------------------------------------------------------

# The exact name that triggered the incident on the IDP1 stack.
_UNSAFE_RUN_ID = "ConfBench (light noise)-20260813-132501"


@pytest.mark.unit
def test_identifier_allow_list_still_rejects_injection():
    """The identifier guard must stay strict — it protects the database name."""
    for bad in ['db"; DROP TABLE x', "db; DROP TABLE x", "db name", "db'x", "db*", ""]:
        with pytest.raises(ValueError):
            index._validate_sql_input(bad, "database")

    # Hyphens and dots are legal — real database names need them.
    assert index._validate_sql_input("idp1-reporting-db", "database")


@pytest.mark.unit
def test_sql_literal_escapes_quotes():
    """Doubling `'` is the complete escape for a Trino single-quoted literal."""
    assert index._sql_literal("O'Brien", "test_run_id") == "O''Brien"
    # A classic literal-context break-out becomes inert data.
    assert index._sql_literal("x' OR '1'='1", "test_run_id") == "x'' OR ''1''=''1"
    # Backslash is NOT an escape character in Trino literals, so it must be left
    # alone here — doubling it would corrupt the matched value.
    assert index._sql_literal("a\\b", "test_run_id") == "a\\b"
    with pytest.raises(ValueError):
        index._sql_literal("", "test_run_id")


@pytest.mark.unit
def test_sql_like_prefix_neutralises_wildcards():
    """LIKE wildcards in a user-chosen name must match literally."""
    # `_` and `%` would otherwise widen the prefix match to other runs.
    assert index._sql_like_prefix("W2_Set", "test_run_id") == "W2\\_Set"
    assert index._sql_like_prefix("50%-set", "test_run_id") == "50\\%-set"
    # The escape character itself is escaped first, so it can't swallow the
    # character that follows it.
    assert index._sql_like_prefix("a\\_b", "test_run_id") == "a\\\\\\_b"
    # Spaces and parentheses — the issue #619 trigger — pass through untouched.
    assert index._sql_like_prefix(_UNSAFE_RUN_ID, "test_run_id") == _UNSAFE_RUN_ID


@pytest.mark.unit
def test_athena_evaluation_metrics_accepts_name_with_spaces_and_parens():
    """The regression: a parenthesised test set name must not raise.

    Before the fix `_validate_sql_input` was applied to test_run_id, which sits
    in a string-literal context, so any run whose test set name contained a
    space or paren failed aggregation outright.
    """
    captured = []

    def fake_execute(query, database):
        captured.append(query)
        return [{}]

    with (
        patch.dict(os.environ, {"ATHENA_DATABASE": "idp1-reporting-db"}),
        patch.object(index, "_execute_athena_query", side_effect=fake_execute),
        patch.object(
            index,
            "_test_run_member_document_ids",
            return_value=[f"{_UNSAFE_RUN_ID}/a.pdf"],
        ),
    ):
        result = index._get_evaluation_metrics_from_athena(_UNSAFE_RUN_ID)

    assert result == {}  # empty Athena result set, but no exception
    assert captured, "query should have been built and executed"
    # The name is interpolated verbatim (nothing to escape) and paired with the
    # ESCAPE clause that _sql_like_prefix's output requires.
    assert f"LIKE '{_UNSAFE_RUN_ID}/%'" in captured[0]
    assert "ESCAPE '\\'" in captured[0]
    assert f"document_id IN ('{_UNSAFE_RUN_ID}/a.pdf')" in captured[0]


@pytest.mark.unit
def test_athena_cost_query_accepts_name_with_spaces_and_parens():
    """Same regression for the cost/metering query."""
    captured = []

    with (
        patch.dict(os.environ, {"ATHENA_DATABASE": "idp1-reporting-db"}),
        patch.object(
            index,
            "_execute_athena_query",
            side_effect=lambda q, d: captured.append(q) or [],
        ),
        patch.object(index, "_lookup_test_run_completed_at", return_value=None),
        patch.object(
            index,
            "_test_run_member_document_ids",
            return_value=[f"{_UNSAFE_RUN_ID}/a.pdf"],
        ),
    ):
        result = index._get_cost_data_from_athena(_UNSAFE_RUN_ID)

    assert result == {"total_cost": 0, "cost_breakdown": {}}
    assert f"LIKE '{_UNSAFE_RUN_ID}/%'" in captured[0]
    # The embedded YYYYMMDD is still parsed out for partition pruning. With no
    # CompletedAt to size the window from, we fall back to the bounded 2-day
    # ``date IN (run_date, run_date+1)`` — see TestCostQueryDateWindow for the
    # derived-window cases.
    assert "date IN ('2026-08-13', '2026-08-14')" in captured[0]


@pytest.mark.unit
class TestCostQueryDateWindow:
    """``metering.date`` became COMPLETION time in the Phase-1 partitioning
    change, so a window fixed at ``run_date``/``run_date+1`` silently drops any
    run whose documents finish more than ~24h after the date embedded in its ID
    (HITL review, throttled or very large batches). The window is now derived
    from the run's own ``CompletedAt``.

    The opposite failure matters too: an unbounded upper edge scanned days of
    raw metering, hit ``HIVE_S3_THROTTLING`` and timed out the resolver's poll
    loop, leaving the UI's cost section empty. Hence the clamp.
    """

    RUN_ID = "lending-test-20260813-101500"

    def test_same_day_completion_keeps_the_two_day_window(self):
        """The overwhelmingly common case must not get more expensive: a run
        that completes the same day yields exactly the pre-change partitions."""
        assert (
            index._cost_query_date_filter(self.RUN_ID, "2026-08-13T11:02:00Z")
            == "AND date IN ('2026-08-13', '2026-08-14')"
        )

    def test_completion_just_before_midnight_still_covers_the_next_day(self):
        """A document completing at 23:58 has its metering row written moments
        later, possibly in the next date partition — that's the +1 day."""
        assert (
            index._cost_query_date_filter(self.RUN_ID, "2026-08-13T23:58:00Z")
            == "AND date IN ('2026-08-13', '2026-08-14')"
        )

    def test_multi_day_run_widens_the_window(self):
        """The regression this fixes: a 3-day HITL run's later completions used
        to fall outside the window and vanish from the reported cost."""
        assert index._cost_query_date_filter(self.RUN_ID, "2026-08-16T09:00:00Z") == (
            "AND date IN ('2026-08-13', '2026-08-14', '2026-08-15', "
            "'2026-08-16', '2026-08-17')"
        )

    def test_window_is_clamped_to_the_configured_maximum(self):
        """A pathological run (abandoned, or a clock problem putting
        CompletedAt months out) must not scan the whole lake."""
        sql = index._cost_query_date_filter(self.RUN_ID, "2026-09-12T09:00:00Z")
        assert sql.count("'") == 2 * (index._COST_QUERY_MAX_PARTITION_DAYS + 1)
        assert "'2026-08-13'" in sql  # run date is always the lower bound
        assert "'2026-09-12'" not in sql  # far edge dropped by the clamp

    def test_unparseable_completed_at_falls_back(self):
        assert (
            index._cost_query_date_filter(self.RUN_ID, "not-a-timestamp")
            == "AND date IN ('2026-08-13', '2026-08-14')"
        )

    def test_completed_at_before_run_date_falls_back_rather_than_inverting(self):
        """If the ID's date and the tracking row disagree, take the wider of the
        two — never emit an empty or inverted range."""
        assert (
            index._cost_query_date_filter(self.RUN_ID, "2026-08-01T09:00:00Z")
            == "AND date IN ('2026-08-13', '2026-08-14')"
        )

    def test_naive_completed_at_is_treated_as_utc(self):
        assert (
            index._cost_query_date_filter(self.RUN_ID, "2026-08-14T09:00:00")
            == "AND date IN ('2026-08-13', '2026-08-14', '2026-08-15')"
        )

    def test_run_id_without_a_date_leaves_the_query_unpruned(self):
        """Pre-existing behavior, unchanged: no parseable date means no filter
        (the selective ``document_id LIKE`` predicate still bounds the result)."""
        assert (
            index._cost_query_date_filter("no-date-here", "2026-08-14T09:00:00Z") == ""
        )

    def test_lookup_ignores_non_string_completed_at(self):
        """A stubbed DynamoDB client returns Mocks, not None. Only a real ISO
        string is usable; anything else must fall back quietly rather than reach
        the parser."""
        fake_table = Mock()
        fake_table.get_item.return_value = {"Item": {"CompletedAt": Mock()}}
        with patch.object(index.dynamodb, "Table", return_value=fake_table):
            with patch.dict(os.environ, {"TRACKING_TABLE": "t"}):
                assert index._lookup_test_run_completed_at(self.RUN_ID) is None

    def test_lookup_returns_the_stored_string(self):
        fake_table = Mock()
        fake_table.get_item.return_value = {
            "Item": {"CompletedAt": "2026-08-16T09:00:00Z"}
        }
        with patch.object(index.dynamodb, "Table", return_value=fake_table):
            with patch.dict(os.environ, {"TRACKING_TABLE": "t"}):
                assert (
                    index._lookup_test_run_completed_at(self.RUN_ID)
                    == "2026-08-16T09:00:00Z"
                )

    def test_lookup_failure_is_survivable(self):
        fake_table = Mock()
        fake_table.get_item.side_effect = RuntimeError("throttled")
        with patch.object(index.dynamodb, "Table", return_value=fake_table):
            with patch.dict(os.environ, {"TRACKING_TABLE": "t"}):
                assert index._lookup_test_run_completed_at(self.RUN_ID) is None


@pytest.mark.unit
def test_stickler_metrics_survive_athena_failure():
    """A failing Athena supplement must not discard good Stickler metrics.

    This is the core of issue #619: Stickler had already computed
    overall_accuracy=0.7232 for the run, but an exception from the *optional*
    Athena split-metrics call propagated out of _aggregate_test_run_metrics and
    into handle_cache_update_request's bare except, so nothing was ever cached.
    """
    stickler_body = {
        "overall_accuracy": 0.7232142857142857,
        "document_count": 10,
        "weighted_overall_scores": {"doc1.pdf": 0.6784},
        "average_confidence": 0.81,
        "confusion_matrix": {"tp": 5},
        "field_metrics": {"Name": {"accuracy": 1.0}},
        "graded_packet_metrics": {"mean": {"final_score": 0.7}},
    }
    mock_payload = Mock()
    mock_payload.read.return_value = json.dumps(
        {"statusCode": 200, "body": json.dumps(stickler_body)}
    )
    mock_lambda = Mock()
    mock_lambda.invoke.return_value = {"Payload": mock_payload}

    with (
        patch.dict(
            os.environ,
            {
                "TEST_EXECUTION_AGGREGATION_FUNCTION_ARN": "arn:aws:lambda:::function:agg"
            },
        ),
        patch.object(index, "lambda_client", mock_lambda),
        patch.object(index, "_get_test_run_config", return_value={}),
        patch.object(index, "_invoke_mlflow_logger"),
        # Both Athena supplements blow up, exactly as they did on the live stack.
        patch.object(
            index,
            "_get_evaluation_metrics_from_athena",
            side_effect=ValueError("test_run_id contains invalid characters"),
        ),
        patch.object(
            index,
            "_get_cost_data_from_athena",
            side_effect=ValueError("test_run_id contains invalid characters"),
        ),
    ):
        result = index._aggregate_test_run_metrics(_UNSAFE_RUN_ID)

    # The Stickler numbers survive...
    assert result["overall_accuracy"] == 0.7232142857142857
    assert result["document_count"] == 10
    assert result["field_metrics"] == {"Name": {"accuracy": 1.0}}
    assert result["average_confidence"] == 0.81
    # ...and the Athena-only extras degrade to their documented "no data" shape
    # rather than taking the whole aggregation down with them.
    assert result["split_classification_metrics"] == {}
    assert result["total_cost"] == 0
    assert result["cost_breakdown"] == {}


def _aggregation_lambda_returning(body):
    payload = Mock()
    payload.read.return_value = json.dumps(
        {"statusCode": 200, "body": json.dumps(body)}
    )
    lambda_client = Mock()
    lambda_client.invoke.return_value = {"Payload": payload}
    return lambda_client


@pytest.mark.unit
def test_a_classification_only_run_keeps_what_athena_cannot_supply():
    """A run with no extractable schema still caches what each document measured.

    Every section of a classification-only run is skipped for extraction, so the
    aggregation finds no comparisons and answers ``document_count`` 0 with the
    graded packet metrics, the classification errors and the excluded documents
    folded in. The Athena fallback that follows supplies none of those three,
    and for such a run only the split metrics and the cost, as mocked here: it
    averages confidence over attribute comparisons, and there are none.
    """
    test_run_id = "classify-only-run"
    graded = {
        "mean": {"final_score": 0.753, "v_measure": 0.756},
        "per_document": {"classify-only-run/p1.pdf": {"final_score": 0.753}},
        "document_count": 1,
    }
    errors = {
        "errors": [
            {
                "doc_key": "classify-only-run/p1.pdf",
                "section_id": "section_2",
                "kind": "split",
                "expected_class": "invoice",
                "predicted_class": "invoice",
                "expected_pages": [1, 2],
                "predicted_pages": [1],
            }
        ],
        "total": 1,
        "documents_affected": 1,
        "truncated": False,
    }
    aggregation = {
        "overall_accuracy": None,
        "weighted_overall_scores": {},
        "split_classification_metrics": {},
        "graded_packet_metrics": graded,
        "classification_errors": errors,
        "excluded_documents": ["classify-only-run/p1.pdf"],
        "excluded_document_count": 1,
        "document_count": 0,
    }
    athena_splits = {"total_pages": 3, "page_level_accuracy": 0.67}
    mock_table = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_EXECUTION_AGGREGATION_FUNCTION_ARN": "arn:aws:lambda:::function:agg",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(
            index, "lambda_client", _aggregation_lambda_returning(aggregation)
        ),
        patch.object(index, "_get_test_run_config", return_value={}),
        patch.object(index, "_invoke_mlflow_logger"),
        patch.object(
            index,
            "_get_evaluation_metrics_from_athena",
            return_value={"split_classification_metrics": athena_splits},
        ),
        patch.object(
            index,
            "_get_cost_data_from_athena",
            return_value={"total_cost": 4.6, "cost_breakdown": {}},
        ),
    ):
        index.handle_cache_update_request(
            {"Records": [{"body": json.dumps({"testRunId": test_run_id})}]}, None
        )

    cached = mock_table.update_item.call_args.kwargs["ExpressionAttributeValues"][
        ":metrics"
    ]
    assert cached["gradedPacketMetrics"] == index.float_to_decimal(graded)
    assert cached["classificationErrors"] == errors
    assert cached["excludedDocumentCount"] == 1
    assert cached["splitClassificationMetrics"] == index.float_to_decimal(athena_splits)
    assert cached["totalCost"] == index.float_to_decimal(4.6)

    # ⚠️ The same write that records the result clears the attempt counter. The
    # sweeper reads that counter as *consecutive* failures when sizing its
    # backoff, but ``ADD`` only ever increments it — so a run that failed a few
    # times, succeeded, and later needs recomputing (a release adding a key to
    # these metrics, or a cache invalidation) would be deferred by up to a day on
    # the strength of failures that are over. Nothing else in the tree clears it,
    # so this assertion is the only thing holding the counter to its meaning.
    expression = mock_table.update_item.call_args.kwargs["UpdateExpression"]
    assert "REMOVE" in expression, expression
    assert trs.CACHE_UPDATE_ATTEMPTS_ATTR in expression.split("REMOVE", 1)[1]


@pytest.mark.unit
def test_an_empty_aggregation_falls_back_without_inventing_fields():
    """An aggregation Lambda older than the carried fields adds none of them.

    The current Lambda answers with every one of them, as an empty value when
    nothing was measured, so only an older one omits them; the fallback result then
    keeps the shape it has with no aggregation answer at all.
    """
    with (
        patch.dict(
            os.environ,
            {
                "TEST_EXECUTION_AGGREGATION_FUNCTION_ARN": "arn:aws:lambda:::function:agg"
            },
        ),
        patch.object(
            index, "lambda_client", _aggregation_lambda_returning({"document_count": 0})
        ),
        patch.object(index, "_get_test_run_config", return_value={}),
        patch.object(index, "_invoke_mlflow_logger"),
        patch.object(index, "_get_evaluation_metrics_from_athena", return_value={}),
        patch.object(
            index,
            "_get_cost_data_from_athena",
            return_value={"total_cost": 0, "cost_breakdown": {}},
        ),
    ):
        result = index._aggregate_test_run_metrics("empty-run")

    assert set(result) == {
        "overall_accuracy",
        "weighted_overall_scores",
        "avg_weighted_overall_score",
        "average_confidence",
        "accuracy_breakdown",
        "split_classification_metrics",
        "total_cost",
        "cost_breakdown",
    }


def _load_aggregation_module():
    spec = importlib.util.spec_from_file_location(
        "aggregation_index",
        os.path.join(
            os.path.dirname(__file__),
            "../../../../patterns/unified/src/test_execution_aggregation_function/index.py",
        ),
    )
    if spec is None or spec.loader is None:
        raise ImportError("Could not load test_execution_aggregation_function module")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
def test_the_aggregation_lambdas_classification_only_answer_survives_the_fallback():
    """The carried fields are the ones the aggregation Lambda actually sends.

    Their keys are spelled out in that Lambda's file and again in the resolver's,
    so here the answer comes from the Lambda's own handler rather than being
    written by hand: a key renamed on either side fails this test instead of
    leaving the fallback with nothing to carry. The handler's document loader is
    mocked to return what a classification-only run's document holds: no
    extraction comparisons and no weighted score, so it is excluded from scoring,
    and a graded score and a classification mismatch from its own evaluation.
    """
    aggregation = _load_aggregation_module()
    test_run_id = "classify-only-run"
    doc_key = f"{test_run_id}/p1.pdf"
    graded_scores = {"final_score": 0.753, "v_measure": 0.756}
    mismatch = {
        "doc_key": doc_key,
        "section_id": "section_1",
        "kind": "class",
        "expected_class": "invoice",
        "predicted_class": "receipt",
        "expected_pages": [1],
        "predicted_pages": [1],
    }

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(
            aggregation,
            "_load_comparison_results",
            return_value=(
                [],
                {},
                {doc_key: graded_scores},
                [doc_key],
                {doc_key: [mismatch]},
            ),
        ),
    ):
        response = aggregation.handler({"test_run_id": test_run_id}, None)

    assert response["statusCode"] == 200

    with (
        patch.dict(
            os.environ,
            {
                "TEST_EXECUTION_AGGREGATION_FUNCTION_ARN": "arn:aws:lambda:::function:agg"
            },
        ),
        patch.object(
            index,
            "lambda_client",
            _aggregation_lambda_returning(json.loads(response["body"])),
        ),
        patch.object(index, "_get_test_run_config", return_value={}),
        patch.object(index, "_invoke_mlflow_logger"),
        patch.object(index, "_get_evaluation_metrics_from_athena", return_value={}),
        patch.object(
            index,
            "_get_cost_data_from_athena",
            return_value={"total_cost": 0, "cost_breakdown": {}},
        ),
    ):
        result = index._aggregate_test_run_metrics(test_run_id)

    assert result["graded_packet_metrics"]["per_document"] == {doc_key: graded_scores}
    assert result["classification_errors"]["errors"] == [mismatch]
    assert result["excluded_document_count"] == 1


@pytest.mark.unit
def test_classification_errors_are_cached_and_served():
    """The aggregator's per-section class detail must survive the cache round-trip.

    Three hops have to agree for this to reach the UI — the aggregation Lambda's
    snake_case key, the camelCase key written to testRunResult, and the read path
    — and each is in a different file, so a rename in one is invisible until the
    panel is silently empty.
    """
    test_run_id = "run-with-class-errors"
    payload = {
        "errors": [
            {
                "doc_key": "d1.pdf",
                "section_id": "section_1",
                "kind": "class",
                "expected_class": "Invoice",
                "predicted_class": "Receipt",
                "expected_pages": [0],
                "predicted_pages": [0],
            }
        ],
        "total": 1,
        "documents_affected": 1,
        "truncated": False,
    }
    mock_table = Mock()
    mock_sqs = Mock()

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(
            index,
            "_aggregate_test_run_metrics",
            return_value={"classification_errors": payload},
        ),
    ):
        index.handle_cache_update_request(
            {"Records": [{"body": json.dumps({"testRunId": test_run_id})}]}, None
        )

    cached = mock_table.update_item.call_args.kwargs["ExpressionAttributeValues"][
        ":metrics"
    ]
    assert cached["classificationErrors"] == payload

    # And the read path serves it rather than dropping it on the floor.
    mock_read_table = Mock()
    mock_read_table.get_item.return_value = {
        "Item": _stale_cache_metadata(
            test_run_id,
            dict(
                _PRE_GRADED_CACHE,
                gradedPacketMetrics={},
                excludedDocumentCount=0,
                classificationErrors=payload,
            ),
        )
    }
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=mock_read_table),
        patch.object(index, "sqs", Mock()),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        result = index.get_test_results(test_run_id)

    assert result["classificationErrors"] == payload


@pytest.mark.unit
def test_a_cache_written_before_this_release_serves_an_empty_panel():
    """An older cache must render as "nothing to show", not crash the query."""
    test_run_id = "run-pre-class-errors"
    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": _stale_cache_metadata(test_run_id, dict(_PRE_GRADED_CACHE))
    }

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", Mock()),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        result = index.get_test_results(test_run_id)

    assert result["classificationErrors"] == {}


@pytest.mark.unit
def test_missing_metrics_requeues_aggregation():
    """get_test_results must re-enqueue when a terminal run has no metrics.

    Nothing else will: the enqueue in get_test_run_status only fires on a status
    *transition*, and the stale-cache re-enqueue only fires when testRunResult
    already exists. Without this the run stays metric-less forever.
    """
    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": {
            "PK": f"testrun#{_UNSAFE_RUN_ID}",
            "SK": "metadata",
            "Status": "COMPLETE",
            "FilesCount": 10,
            "CompletedFiles": 10,
            "FailedFiles": 0,
            # No testRunResult -> aggregation failed on its one attempt.
        }
    }
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_claim_cache_update_slot", return_value=True),
    ):
        result = index.get_test_results(_UNSAFE_RUN_ID)

    assert result["status"] == "COMPLETE"
    mock_sqs.send_message.assert_called_once()
    body = json.loads(mock_sqs.send_message.call_args.kwargs["MessageBody"])
    assert body == {"testRunId": _UNSAFE_RUN_ID}


@pytest.mark.unit
def test_aborted_run_without_metrics_does_not_requeue():
    """An ABORTED run is not eligible for aggregation, matching the enqueue
    condition on the status-transition path."""
    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": {
            "PK": "testrun#aborted-run",
            "SK": "metadata",
            "Status": "ABORTED",
            "FilesCount": 10,
            "CompletedFiles": 4,
            "FailedFiles": 0,
            "CompletedFilesCounted": True,
        }
    }
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
    ):
        result = index.get_test_results("aborted-run")

    assert result["status"] == "ABORTED"
    mock_sqs.send_message.assert_not_called()


def _status_table_for(
    test_run_id, files, stored_status, with_metrics=False, queued_at=None
):
    """Mock tracking table where every file is fully processed and evaluated."""
    metadata = {
        "PK": f"testrun#{test_run_id}",
        "SK": "metadata",
        "Status": stored_status,
        "Files": files,
        "FilesCount": len(files),
        "CompletedAt": "2026-08-13T13:27:11.869523Z",
    }
    if with_metrics:
        metadata["testRunResult"] = {"overallAccuracy": 0.72}
    if queued_at is not None:
        metadata["CacheUpdateQueuedAt"] = queued_at

    def get_item(Key):
        if Key["PK"] == f"testrun#{test_run_id}":
            return {"Item": metadata}
        return {"Item": {"ObjectStatus": "COMPLETED", "EvaluationStatus": "COMPLETED"}}

    mock_table = Mock()
    mock_table.get_item.side_effect = get_item
    return mock_table


@pytest.mark.unit
def test_status_selfheals_when_already_terminal_without_metrics():
    """The observed symptom: EVALUATING badge with 10/10 processed, 0 evaluating.

    The run already reached COMPLETE on an earlier call, so the transition
    enqueue does not fire. This call must enqueue anyway, otherwise the badge
    never clears.
    """
    files = [f"doc{i}.pdf" for i in range(10)]
    mock_table = _status_table_for(_UNSAFE_RUN_ID, files, stored_status="COMPLETE")
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_claim_cache_update_slot", return_value=True),
    ):
        result = index.get_test_run_status(_UNSAFE_RUN_ID)

    # The reported state that looked self-contradictory to the user.
    assert result["status"] == "EVALUATING"
    assert result["completedFiles"] == 10
    assert result["evaluatingFiles"] == 0
    # ...now accompanied by a recovery attempt.
    mock_sqs.send_message.assert_called_once()


@pytest.mark.unit
def test_status_does_not_requeue_once_metrics_are_cached():
    """Convergence: once testRunResult exists, COMPLETE is reported and no
    further aggregation is enqueued."""
    files = [f"doc{i}.pdf" for i in range(10)]
    mock_table = _status_table_for(
        "good-run", files, stored_status="COMPLETE", with_metrics=True
    )
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
    ):
        result = index.get_test_run_status("good-run")

    assert result["status"] == "COMPLETE"
    mock_sqs.send_message.assert_not_called()


@pytest.mark.unit
def test_cache_update_throttle_collapses_concurrent_enqueues():
    """Three concurrent readers raced during the incident, each firing its own
    redundant aggregation. The conditional-write claim collapses them to one."""
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index, "sqs", mock_sqs),
        # Loser of the race: the condition expression failed.
        patch.object(index, "_claim_cache_update_slot", return_value=False),
    ):
        assert index._queue_cache_update("run-1") is False

    mock_sqs.send_message.assert_not_called()

    # throttle_seconds=0 bypasses the claim entirely (used for forced backfills).
    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_claim_cache_update_slot", return_value=False),
    ):
        assert index._queue_cache_update("run-1", throttle_seconds=0) is True

    mock_sqs.send_message.assert_called_once()


@pytest.mark.unit
def test_claim_cache_update_slot_fails_open():
    """A broken throttle must never block a legitimate recompute."""
    mock_table = Mock()
    mock_table.update_item.side_effect = Exception("dynamo unavailable")

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
    ):
        assert index._claim_cache_update_slot("run-1", 300) is True


@pytest.mark.unit
def test_claim_cache_update_slot_denies_on_condition_failure():
    """A ConditionalCheckFailedException means someone else already claimed it."""
    from botocore.exceptions import ClientError

    mock_table = Mock()
    mock_table.update_item.side_effect = ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem"
    )

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
    ):
        assert index._claim_cache_update_slot("run-1", 300) is False


# ---------------------------------------------------------------------------
# Follow-up to #619 review: the "terminal but no metrics -> EVALUATING" rule is
# now defined once, and the throttle window is read from the item already in
# hand rather than by attempting a conditional write on every 5-second poll.
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "status,has_metrics,expected",
    [
        # Terminal and metrics missing -> the aggregation really is outstanding.
        ("COMPLETE", False, "EVALUATING"),
        ("PARTIAL_COMPLETE", False, "EVALUATING"),
        # Metrics present -> report the true status.
        ("COMPLETE", True, "COMPLETE"),
        ("PARTIAL_COMPLETE", True, "PARTIAL_COMPLETE"),
        # ABORTED is terminal but is NOT eligible for aggregation, so it must
        # never be masked as EVALUATING however its metrics look.
        ("ABORTED", False, "ABORTED"),
        ("ABORTED", True, "ABORTED"),
        # Non-terminal statuses pass straight through.
        ("RUNNING", False, "RUNNING"),
        ("QUEUED", False, "QUEUED"),
    ],
)
def test_display_status_rule(status, has_metrics, expected):
    """One truth table for the badge, shared by all three resolvers."""
    item = {"testRunResult": {"overallAccuracy": 0.7}} if has_metrics else {}
    assert index._display_status(item, status) == expected
    assert index._awaiting_metrics(item, status) is (expected == "EVALUATING")


@pytest.mark.unit
def test_build_test_run_list_uses_shared_rule_but_does_not_enqueue():
    """The list view shows EVALUATING but must not fan out an enqueue per row.

    One list render covers an arbitrary number of runs; enqueueing for each stuck
    row would turn a page load into a burst of multi-minute aggregations. The
    per-row getTestRunStatus poll drives recovery instead.
    """
    items = [
        {
            "TestRunId": "stuck-1",
            "Status": "COMPLETE",
            "CreatedAt": "2026-08-13T13:25:01.571600Z",
        },
        {
            "TestRunId": "stuck-2",
            "Status": "PARTIAL_COMPLETE",
            "CreatedAt": "2026-08-13T13:25:01.571600Z",
        },
        {
            "TestRunId": "aborted-1",
            "Status": "ABORTED",
            "CreatedAt": "2026-08-13T13:25:01.571600Z",
        },
        {
            "TestRunId": "good-1",
            "Status": "COMPLETE",
            "testRunResult": {"overallAccuracy": 0.72},
            "CreatedAt": "2026-08-13T13:25:01.571600Z",
        },
    ]
    mock_sqs = Mock()

    with patch.object(index, "sqs", mock_sqs):
        result = index._build_test_run_list(items)

    by_id = {r["testRunId"]: r["status"] for r in result}
    assert by_id["stuck-1"] == "EVALUATING"
    assert by_id["stuck-2"] == "EVALUATING"
    assert by_id["aborted-1"] == "ABORTED"
    assert by_id["good-1"] == "COMPLETE"
    # The regression this pins: rendering a list is not a write path.
    mock_sqs.send_message.assert_not_called()


@pytest.mark.unit
def test_cache_update_recently_queued_window():
    """Recent -> suppress; stale/absent/garbage -> fall through to the claim."""
    now = datetime.now(timezone.utc)

    # Inside the window.
    assert index._cache_update_recently_queued(
        {"CacheUpdateQueuedAt": (now - timedelta(seconds=30)).isoformat()}, 300
    )
    # Outside the window -> due for another attempt.
    assert not index._cache_update_recently_queued(
        {"CacheUpdateQueuedAt": (now - timedelta(seconds=301)).isoformat()}, 300
    )
    # Never queued.
    assert not index._cache_update_recently_queued({}, 300)
    # Throttling explicitly disabled.
    assert not index._cache_update_recently_queued(
        {"CacheUpdateQueuedAt": now.isoformat()}, 0
    )
    # Unreadable value must not silently suppress recovery.
    assert not index._cache_update_recently_queued(
        {"CacheUpdateQueuedAt": "not-a-timestamp"}, 300
    )
    assert not index._cache_update_recently_queued({"CacheUpdateQueuedAt": 12345}, 300)
    # A naive timestamp is treated as UTC rather than raising on the subtraction.
    assert index._cache_update_recently_queued(
        {"CacheUpdateQueuedAt": now.replace(tzinfo=None).isoformat()}, 300
    )
    # A future timestamp (clock skew) is not treated as "recent" in a way that
    # could suppress recovery forever -- negative age falls through.
    assert not index._cache_update_recently_queued(
        {"CacheUpdateQueuedAt": (now + timedelta(seconds=60)).isoformat()}, 300
    )


@pytest.mark.unit
def test_status_poll_skips_conditional_write_when_recently_queued():
    """The hot path: a 5-second poll on a stuck run must not write to DynamoDB.

    A rejected conditional write still consumes write capacity, so with the
    aggregation already in flight the poll should not attempt one at all.
    """
    files = [f"doc{i}.pdf" for i in range(10)]
    recent = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
    mock_table = _status_table_for(
        "in-flight-run", files, stored_status="COMPLETE", queued_at=recent
    )
    mock_sqs = Mock()
    mock_claim = Mock(return_value=True)

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_claim_cache_update_slot", mock_claim),
    ):
        result = index.get_test_run_status("in-flight-run")

    # Still reports the outstanding aggregation to the user...
    assert result["status"] == "EVALUATING"
    assert result["completedFiles"] == 10
    # ...without a duplicate enqueue or the conditional write behind it.
    mock_sqs.send_message.assert_not_called()
    mock_claim.assert_not_called()
    mock_table.update_item.assert_not_called()


@pytest.mark.unit
def test_status_poll_retries_once_throttle_window_expires():
    """Convergence: after the window lapses, recovery is attempted again."""
    files = [f"doc{i}.pdf" for i in range(10)]
    stale = (datetime.now(timezone.utc) - timedelta(seconds=400)).isoformat()
    mock_table = _status_table_for(
        "stale-claim-run", files, stored_status="COMPLETE", queued_at=stale
    )
    mock_sqs = Mock()

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", mock_sqs),
        patch.object(index, "_claim_cache_update_slot", return_value=True),
    ):
        result = index.get_test_run_status("stale-claim-run")

    assert result["status"] == "EVALUATING"
    mock_sqs.send_message.assert_called_once()


@pytest.mark.unit
def test_average_weighted_overall_score():
    """The resolver's local roll-up of the per-document weighted scores.

    Mirrors ``average_weighted_overall_score`` in the test execution aggregation
    Lambda; the two are separate copies because this Lambda ships without
    ``idp_common``, so the behaviour has to be pinned on both sides.
    """
    assert index._average_weighted_overall_score(
        {"doc1.pdf": 0.9, "doc2.pdf": 0.7}
    ) == pytest.approx(0.8)

    # DynamoDB hands back Decimal, which must average to a plain float.
    averaged = index._average_weighted_overall_score(
        {"doc1.pdf": Decimal("0.9"), "doc2.pdf": Decimal("0.7")}
    )
    assert averaged == pytest.approx(0.8)
    assert isinstance(averaged, float)

    # None and non-finite values are excluded from numerator AND denominator, so
    # one unscored document can't drag the run-level figure down and one NaN
    # can't poison the whole mean. Matches the UI's parseWeightedOverallScoresFinite.
    assert index._average_weighted_overall_score(
        {"doc1.pdf": 0.9, "doc2.pdf": 0.7, "doc3.pdf": None}
    ) == pytest.approx(0.8)
    assert index._average_weighted_overall_score(
        {"doc1.pdf": 0.9, "doc2.pdf": 0.7, "doc3.pdf": float("nan")}
    ) == pytest.approx(0.8)
    assert index._average_weighted_overall_score(
        {"doc1.pdf": 0.9, "doc2.pdf": 0.7, "doc3.pdf": float("inf")}
    ) == pytest.approx(0.8)

    # No usable scores -> None, never 0.0 (which would read as "perfectly bad").
    assert index._average_weighted_overall_score({}) is None
    assert index._average_weighted_overall_score(None) is None
    assert index._average_weighted_overall_score({"doc1.pdf": None}) is None


@pytest.mark.unit
def test_resolve_avg_weighted_overall_score_keeps_a_legitimate_zero():
    """A supplied 0.0 is a real score and must survive the fallback.

    The regression this pins: a truthiness check would treat 0.0 as "absent" and
    recompute, which returns None when the per-document map isn't in the cache —
    silently turning a run that scored 0 into a run with no score at all.
    """
    assert index._resolve_avg_weighted_overall_score(0.0, None) == 0.0
    assert index._resolve_avg_weighted_overall_score(Decimal("0"), {}) == 0.0

    # A supplied value always wins over recomputation, even when both exist.
    assert index._resolve_avg_weighted_overall_score(
        0.5, {"doc1.pdf": 0.9}
    ) == pytest.approx(0.5)

    # Absent -> recompute from the per-document map.
    assert index._resolve_avg_weighted_overall_score(
        None, {"doc1.pdf": 0.9, "doc2.pdf": 0.7}
    ) == pytest.approx(0.8)

    # Absent with nothing to recompute from -> None.
    assert index._resolve_avg_weighted_overall_score(None, None) is None


@pytest.mark.unit
def test_pre_existing_cache_gets_avg_weighted_score_recomputed():
    """Runs cached before ``avgWeightedOverallScore`` existed still report it.

    ``_PRE_GRADED_CACHE`` is the real shape of a historical cache entry: it has
    ``weightedOverallScores`` but no run-level average. Without the recompute
    fallback the field would resolve to null for every run that predates it.
    """
    test_run_id = "run-pre-avg-weighted"
    cache = dict(_PRE_GRADED_CACHE)
    cache["weightedOverallScores"] = {"doc1.pdf": Decimal("0.9"), "doc2.pdf": None}
    assert "avgWeightedOverallScore" not in cache

    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": _stale_cache_metadata(test_run_id, cache)
    }

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", Mock()),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        result = index.get_test_results(test_run_id)

    assert result["avgWeightedOverallScore"] == pytest.approx(0.9)


@pytest.mark.unit
class TestDraftLabelingRunsAreNotAwaitingMetrics:
    """A draft-labeling run CREATES the baseline, so it can never have metrics.

    Treating one as "awaiting" cost twice: it badged EVALUATING indefinitely
    (observed live — a run COMPLETE with 100/100 documents processed and
    CompletedAt set, still EVALUATING three days later), and every view enqueued a
    full aggregation, re-reading every document's results.json from S3, to compute
    extraction metrics that are structurally empty because there is nothing to
    score against.
    """

    def test_a_draft_labeling_run_is_never_awaiting_metrics(self):
        item = {
            "Status": "COMPLETE",
            "Purpose": "draft-labeling",
            "FilesCount": 100,
            "CompletedFiles": 100,
        }

        assert index._awaiting_metrics(item, "COMPLETE") is False
        # And therefore does not render the EVALUATING badge.
        assert index._display_status(item, "COMPLETE") == "COMPLETE"

    def test_a_scoring_run_with_no_metrics_still_awaits(self):
        """The behaviour this must not break: a real scored run genuinely is
        pending its aggregation, and the badge is how that is communicated."""
        item = {"Status": "COMPLETE", "Purpose": "scoring"}

        assert index._awaiting_metrics(item, "COMPLETE") is True
        assert index._display_status(item, "COMPLETE") == "EVALUATING"

    def test_a_scoring_run_with_metrics_does_not_await(self):
        item = {"Status": "COMPLETE", "Purpose": "scoring", "testRunResult": {"x": 1}}

        assert index._awaiting_metrics(item, "COMPLETE") is False

    def test_a_run_predating_Purpose_falls_back_to_its_context(self):
        """Records created before Purpose was persisted carry only the free-text
        Context. Matched exactly, not as a substring: a user-typed context that
        merely mentions labeling must not silently suppress a real run's badge."""
        legacy = {"Status": "COMPLETE", "Context": "Draft labeling run"}
        assert index._awaiting_metrics(legacy, "COMPLETE") is False

        lookalike = {"Status": "COMPLETE", "Context": "Draft labeling run for Q3"}
        assert index._awaiting_metrics(lookalike, "COMPLETE") is True

    def test_purpose_wins_over_a_misleading_context(self):
        """A persisted Purpose is authoritative; Context is user-supplied text."""
        item = {
            "Status": "COMPLETE",
            "Purpose": "scoring",
            "Context": "Draft labeling run",
        }

        assert index._awaiting_metrics(item, "COMPLETE") is True

    def test_the_purpose_is_reported_to_the_ui_not_just_used_internally(self):
        """The rule has one home, and the UI has to be able to reach the verdict.

        Without this the UI can only guess from the free-text Context, which is the
        very thing the exact-match fallback exists to distrust — and it warned that
        accuracy metrics "are not available" on a run that can never have them,
        describing the expected outcome as a fault.
        """
        draft = {"Status": "COMPLETE", "Purpose": "draft-labeling"}
        scoring = {"Status": "COMPLETE", "Purpose": "scoring"}

        assert index._is_draft_labeling_run(draft) is True
        assert index._is_draft_labeling_run(scoring) is False

        # The same distrust of Context that _awaiting_metrics applies.
        assert index._is_draft_labeling_run({"Context": "Draft labeling run"}) is True
        assert (
            index._is_draft_labeling_run({"Context": "Draft labeling run for Q3"})
            is False
        )


# --------------------------------------------------------------------------- #
# Evaluation that never runs, and the run status that waited for it anyway
# (#1330)
#
# A document's EvaluationStatus is what tells this resolver whether a document
# is finished. Its default for a value it does not recognise is "still
# evaluating", and a run holding one such document cannot reach a terminal
# status — so a status the pipeline writes but this file does not name, or one
# the pipeline never writes at all, pins the run at EVALUATING with every
# document showing Completed and no timeout anywhere to break the tie. Both
# shapes existed: DISABLED was not written, and TIMED_OUT was unnamed.
# --------------------------------------------------------------------------- #

_EVALUATION_FUNCTION = os.path.join(
    os.path.dirname(__file__),
    "../../../../patterns/unified/src/evaluation_function/index.py",
)


# The attribute's other two writers. Promoting a document to an evaluation
# baseline overwrites EvaluationStatus with one of these, so a test-run document
# promoted from the document list arrives in the run-status loop carrying one —
# a value the pipeline's enum does not contain and which the loop therefore has
# to classify anyway. Read from source for the same reason as the enum.
#
# ⚠️ What is NOT checked: that these are still the only writers. The three are
# the writers as of #1330, established by grepping the tree for somewhere a
# status *originates* rather than is copied along —
#
#     git ls-files '*.py' | xargs grep -nE \
#         'evaluation_status *=[^=]|_set_evaluation_status\(|EvaluationStatus\.[A-Z]'
#
# and all three alternatives are load-bearing: the first finds the pipeline's
# attribute assignment, the second is the only way the SDK writer appears (it
# goes through a helper, so a pattern matching assignments alone reports that
# file clean — which is this probe's own version of the mistake the residual
# exists to flag), and the third catches an enum member used at a new call site.
# No counts are quoted, because the thing worth knowing is which files come back,
# not how many lines do.
#
# A fourth writer added later fails nothing here, and no cheap derivation
# separates a status literal from the environment-variable names that share the
# prefix (EVALUATION_BASELINE_BUCKET and friends appear in twenty tracked
# files). So this is a declared residual, not a closure: the closure below is
# over the values these three writers can set, and the two sanity assertions in
# the test are what stop a writer going quietly inert.
_BASELINE_STATUS_WRITERS = (
    os.path.join(
        os.path.dirname(__file__),
        *([os.pardir] * 4),
        "nested",
        "api-resolvers",
        "src",
        "lambda",
        "copy_to_baseline_resolver",
        "index.py",
    ),
    os.path.join(
        os.path.dirname(__file__),
        *([os.pardir] * 4),
        "lib",
        "idp_sdk",
        "idp_sdk",
        "_core",
        "evaluation_processor.py",
    ),
)


def _pipeline_evaluation_statuses():
    """Every ``EvaluationStatus`` value the pipeline can write, read from source.

    Parsed rather than imported, because all this needs is the enum's members
    and parsing cannot run the module's import-time code at all. Naming the path
    as one slash-joined literal is deliberate: that spelling is what enrols the
    module in ``test_handler_imports_are_region_free``'s census, and it belongs
    there — it imports cleanly with no AWS environment at all.
    """
    import ast

    tree = ast.parse(open(_EVALUATION_FUNCTION).read())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "EvaluationStatus":
            return {
                stmt.value.value
                for stmt in node.body
                if isinstance(stmt, ast.Assign)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            }
    raise AssertionError("EvaluationStatus enum not found in the evaluation function")


def _baseline_copy_statuses():
    """The ``BASELINE_*`` values the two copy-to-baseline writers can set.

    Collected by scanning their source for the literals rather than listing them
    here, so a fourth outcome added to either writer widens the universe the
    closure test below is checked against instead of silently falling outside it.

    The lookarounds matter: without them the pattern also matches the tail of
    ``EVALUATION_BASELINE_BUCKET``, and an environment-variable name would be
    demanded of the run-status classification as though it were a status.
    """
    found = set()
    for path in _BASELINE_STATUS_WRITERS:
        found |= set(
            re.findall(r"(?<![A-Z_])BASELINE_[A-Z_]+(?![A-Z_])", open(path).read())
        )
    return found


@pytest.mark.unit
def test_every_evaluation_status_any_writer_can_set_is_classified():
    """The class-level guard, and the reason this is a test rather than a comment.

    Both halves of #1330 were a status the run-status loop had no branch for.
    Counting an unknown one as evaluating is the right default for a *reader*
    (a status it cannot interpret may well mean work in progress) and a terrible
    one as a steady state, because nothing ever revisits the decision. So the
    rule enforced here is a closure: every value ANY writer of the attribute can
    set is classified as settled, unsuccessful or in-flight, and in exactly one
    of the three. Adding a status to any of those writers without coming here
    fails this test.

    The universe is every known writer, not the pipeline's enum alone, because
    the enum is only one of three and the other two were the easiest thing to
    miss:
    they describe a different activity (promoting a document to a baseline) and
    write over whatever evaluation left in the attribute. A closure asserted
    over one writer would have read as cover for all of them.
    """
    statuses = _pipeline_evaluation_statuses() | _baseline_copy_statuses()
    # Sanity-check both parses: an empty or tiny set would make the closure
    # assertion below vacuously true.
    assert {"COMPLETED", "FAILED", "RUNNING", "DISABLED", "TIMED_OUT"} <= statuses
    assert {
        "BASELINE_COPYING",
        "BASELINE_AVAILABLE",
        "BASELINE_ERROR",
    } <= statuses

    partitions = {
        "settled": index._EVAL_STATUS_SETTLED,
        "unsuccessful": index._EVAL_STATUS_UNSUCCESSFUL,
        "in flight": index._EVAL_STATUS_IN_FLIGHT,
    }
    for status in statuses:
        holders = [name for name, values in partitions.items() if status in values]
        assert holders, (
            f"EvaluationStatus {status} is classified nowhere in the run-status "
            "loop, so every test run containing such a document will report "
            "EVALUATING indefinitely"
        )
        assert len(holders) == 1, (
            f"EvaluationStatus {status} is in more than one partition: {holders}"
        )

    # And nothing is classified that no writer can produce — a stale entry here
    # is a branch no document can reach, which reads as cover it is not.
    classified = set().union(*partitions.values())
    assert classified <= statuses, (
        f"classified but unwritable: {sorted(classified - statuses)}"
    )


def _run_table(test_run_id, files, eval_status, stored_status="RUNNING", metadata=None):
    """Mock tracking table: every file processed, each with ``eval_status``.

    ``eval_status`` may be a single value applied to every file, or a list of one
    value per file. ``None`` means the attribute is absent, which is the shape a
    document processed with evaluation switched off had before #1330.
    """
    per_file = (
        eval_status if isinstance(eval_status, list) else [eval_status] * len(files)
    )
    assert len(per_file) == len(files)
    by_key = dict(zip(files, per_file))

    item = {
        "PK": f"testrun#{test_run_id}",
        "SK": "metadata",
        "Status": stored_status,
        "Files": files,
        "FilesCount": len(files),
    }
    item.update(metadata or {})

    def get_item(Key):
        if Key["PK"] == f"testrun#{test_run_id}":
            return {"Item": item}
        file_key = Key["PK"].split("/", 1)[1]
        doc = {"ObjectStatus": "COMPLETED"}
        if by_key[file_key] is not None:
            doc["EvaluationStatus"] = by_key[file_key]
        return {"Item": doc}

    def update_item(Key, UpdateExpression=None, ExpressionAttributeValues=None, **kw):
        # Applied for real, so a reader called after the status transition sees
        # what the transition stored. The Executions list reads the stored
        # Status, which is the asymmetry the cross-reader test below is about.
        if ":status" in (ExpressionAttributeValues or {}):
            item["Status"] = ExpressionAttributeValues[":status"]
        return {}

    mock_table = Mock()
    mock_table.get_item.side_effect = get_item
    mock_table.update_item.side_effect = update_item
    # The run record itself, for a reader that takes the item rather than an id.
    mock_table.metadata = item
    return mock_table


def _status_of(test_run_id, mock_table, sqs=None):
    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", sqs or Mock()),
        patch.object(index, "_claim_cache_update_slot", return_value=True),
    ):
        return index.get_test_run_status(test_run_id)


@pytest.mark.unit
def test_a_run_whose_documents_skipped_evaluation_reaches_a_terminal_status():
    """The reported bug: evaluation.enabled false, every document Completed, run
    stuck on EVALUATING.

    The run now settles as COMPLETE and an aggregation is enqueued, which is
    what clears the badge one pass later (and is where the run's cost comes
    from). Both halves matter: a terminal status with nothing enqueued is how
    the first version of this fix left a run with no ground truth stuck in a
    different way — see the cross-reader test below.
    """
    files = [f"doc{i}.pdf" for i in range(3)]
    table = _run_table("off-run", files, "DISABLED")
    sqs = Mock()
    result = _status_of("off-run", table, sqs=sqs)

    assert table.metadata["Status"] == "COMPLETE"
    assert result["completedFiles"] == 3
    assert result["evaluatingFiles"] == 0
    assert result["progress"] == 100
    sqs.send_message.assert_called_once()


@pytest.mark.unit
def test_a_run_that_skipped_evaluation_reports_complete_once_aggregated():
    """And converges, rather than reporting EVALUATING for good.

    One pass of the cache update is enough however little the aggregation found,
    which is the convergence the badge rule relies on.
    """
    files = [f"doc{i}.pdf" for i in range(3)]
    table = _run_table(
        "off-run-cached",
        files,
        "DISABLED",
        stored_status="COMPLETE",
        metadata={"testRunResult": {"overallAccuracy": None, "totalCost": 1.25}},
    )
    sqs = Mock()
    result = _status_of("off-run-cached", table, sqs=sqs)

    assert result["status"] == "COMPLETE"
    assert result["completedFiles"] == 3
    sqs.send_message.assert_not_called()


@pytest.mark.unit
def test_a_timed_out_evaluation_is_a_failure_not_an_eternal_wait():
    """TIMED_OUT is terminal. It was in no branch, so it fell to the unknown-status
    default and held the whole run short of a terminal status — the same symptom
    as #1330 from a different direction, and reachable since #917 made the
    timeout path stamp it."""
    files = ["a.pdf", "b.pdf", "c.pdf"]
    mock_table = _run_table(
        "timeout-run",
        files,
        ["COMPLETED", "TIMED_OUT", "COMPLETED"],
        # Two documents were scored, so metrics do exist for this run; cache them
        # so the assertion is about the counting rather than about the separate
        # "terminal but not yet aggregated" badge rule.
        metadata={"testRunResult": {"overallAccuracy": 0.9}},
    )
    result = _status_of("timeout-run", mock_table)

    assert result["status"] == "PARTIAL_COMPLETE"
    assert result["failedFiles"] == 1
    assert result["evaluatingFiles"] == 0


@pytest.mark.unit
def test_an_unrecorded_status_completes_when_the_run_disabled_evaluation():
    """The rescue for a run that predates the DISABLED stamp.

    Such a run's documents carry no EvaluationStatus at all and nothing will ever
    write one, so the only remaining evidence is the configuration the run
    captured. Without this, deploying the fix leaves every already-stuck run
    stuck.
    """
    files = ["a.pdf", "b.pdf"]
    table = _run_table(
        "legacy-off-run",
        files,
        None,
        metadata={"Config": {"evaluation": {"enabled": False}}},
    )
    result = _status_of("legacy-off-run", table)

    assert table.metadata["Status"] == "COMPLETE"
    assert result["completedFiles"] == 2
    assert result["evaluatingFiles"] == 0


@pytest.mark.unit
def test_an_unrecorded_status_still_means_evaluating_when_evaluation_is_on():
    """The case the old branch was written for, which must keep working.

    A document whose evaluation genuinely has not started yet looks exactly like
    one that will never be evaluated. Reading the configuration is what separates
    them; reading neither, and completing the run regardless, would report
    results before they exist.
    """
    files = ["a.pdf", "b.pdf"]
    mock_table = _run_table(
        "on-run", files, None, metadata={"Config": {"evaluation": {"enabled": True}}}
    )
    result = _status_of("on-run", mock_table)

    assert result["status"] == "EVALUATING"
    assert result["evaluatingFiles"] == 2
    assert result["completedFiles"] == 0


@pytest.mark.unit
def test_evaluation_status_casing_does_not_decide_whether_a_run_can_finish():
    """Writers have been inconsistent about casing, which the other two document
    probes in this file already normalize for. Here it is not cosmetic: an
    unexpected spelling lands in the unknown-status branch and the run never
    finishes."""
    files = ["a.pdf", "b.pdf"]
    mock_table = _run_table(
        "case-run",
        files,
        "completed",
        metadata={"testRunResult": {"overallAccuracy": 0.9}},
    )
    result = _status_of("case-run", mock_table)

    assert result["status"] == "COMPLETE"
    assert result["completedFiles"] == 2


@pytest.mark.unit
def test_a_blank_status_is_read_as_unrecorded_rather_than_unrecognised():
    """An empty string means nothing was written, which is the unrecorded case
    (and so answerable from the configuration), not an unknown status."""
    files = ["a.pdf"]
    table = _run_table(
        "blank-run",
        files,
        "   ",
        metadata={"Config": {"evaluation": {"enabled": False}}},
    )
    _status_of("blank-run", table)

    assert table.metadata["Status"] == "COMPLETE"


@pytest.mark.unit
def test_an_unrecognised_status_keeps_the_conservative_default():
    """Not every unknown value can be assumed finished. A status this file does
    not know may well mean work in progress, so the default stays "evaluating" —
    the closure test above is what stops that default becoming a run's permanent
    state."""
    files = ["a.pdf"]
    result = _status_of("odd-run", _run_table("odd-run", files, "REJUVENATING"))

    assert result["status"] == "EVALUATING"
    assert result["evaluatingFiles"] == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "stored",
    [
        False,
        True,
        "false",
        "False",
        "FALSE",
        "true",
        "no",
        "off",
        "0",
        "1",
        0,
        1,
        # Decimal is the type both storage shapes actually produce for a number:
        # the compressed path parses with parse_float=Decimal and DynamoDB hands
        # back Decimal on the legacy-inline path. A sweep of ints alone would not
        # have covered either.
        Decimal(0),
        Decimal("0.0"),
        Decimal(1),
        0.0,
        1.0,
    ],
)
def test_the_disabled_reading_agrees_with_the_pipelines(stored):
    """Both ends must read ``evaluation.enabled`` the same way.

    The pipeline reads it through pydantic (``EvaluationConfig.enabled: bool``),
    which accepts several string spellings as well as real booleans — a stored
    ``"false"`` genuinely stops evaluation running. This resolver decides, from
    the same value, whether to stop waiting for results. If the two disagree, one
    of them is wrong about whether any document was scored.

    Compared against the real model rather than a hand-written table of
    expectations, because a table is exactly what would drift from pydantic's
    coercion rules and the divergence would be invisible in review.
    """
    from idp_common.config.models import EvaluationConfig

    pipeline_disabled = not EvaluationConfig(enabled=stored).enabled
    item = {"Config": {"evaluation": {"enabled": stored}}}

    assert index._ran_with_evaluation_disabled(item) is pipeline_disabled


@pytest.mark.unit
@pytest.mark.parametrize(
    "config",
    [
        {},
        {"evaluation": {}},
        {"evaluation": {"model": "nova-pro"}},
        {"evaluation": "enabled"},
        # A value pydantic itself would reject. Evaluation cannot be reported as
        # skipped on the strength of a configuration the pipeline could not even
        # load — a wrong "disabled" verdict reports a run complete while results
        # are still arriving.
        {"evaluation": {"enabled": "maybe"}},
        # Padded spellings are in the same category and are the easy mistake,
        # because they are one `.strip()` away from reading as disabled and look
        # harmless. Pydantic rejects every one of them, so a configuration
        # spelled this way fails to load in every pipeline step and no document
        # in that run was ever scored *or* deliberately skipped.
        {"evaluation": {"enabled": " false"}},
        {"evaluation": {"enabled": "false "}},
        {"evaluation": {"enabled": "\tfalse"}},
    ],
)
def test_only_a_configuration_that_says_so_counts_as_disabled(config):
    """``enabled`` defaults to true, so silence is not consent here."""
    assert index._ran_with_evaluation_disabled({"Config": config}) is False


@pytest.mark.unit
def test_the_disabled_reading_works_on_the_shape_runs_are_actually_stored_in():
    """Runs store their configuration gzipped, not inline.

    The inline form the other tests use is the legacy one. A check that only
    worked on it would pass everywhere and answer False for every run created
    since compression landed — i.e. for every run that can hit #1330.
    """
    body = json.dumps({"evaluation": {"enabled": False}}).encode("utf-8")
    item = {
        "_config_storage": "compressed",
        "_compressed_config": gzip.compress(body),
    }

    assert index._ran_with_evaluation_disabled(item) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "eval_status,config",
    [
        # Evaluation switched off: nothing will ever be scored.
        ("DISABLED", {"evaluation": {"enabled": False}}),
        # No published ground truth: also never scored, but evaluation was ON —
        # the shape the first version of this fix broke, because the per-row poll
        # could see "nothing was scored" from the documents and the Executions
        # list could not see it at all.
        ("NO_BASELINE", {"evaluation": {"enabled": True}}),
        # Ordinary scored run, as a control.
        ("COMPLETED", {"evaluation": {"enabled": True}}),
    ],
)
def test_the_badge_rule_gives_every_reader_the_same_answer(eval_status, config):
    """Three resolvers surface the badge and they do not see the same things.

    Only ``get_test_run_status`` reads a run's documents; ``_build_test_run_list``
    and ``get_test_results`` read the run record. So any input to the badge rule
    that is not on the record splits the badge in two — and because the two then
    disagree about whether an aggregation is outstanding, *neither* enqueues one,
    so the split is permanent. Measured, before this assertion existed: a run
    with no published ground truth reported COMPLETE on the poll and EVALUATING
    in the list, with no aggregation ever queued.
    """
    files = ["a.pdf", "b.pdf"]
    table = _run_table("agree-run", files, eval_status, metadata={"Config": config})
    table.metadata["TestRunId"] = "agree-run"

    polled = _status_of("agree-run", table)
    listed = index._build_test_run_list([table.metadata])[0]["status"]

    assert polled["status"] == listed, (
        f"the per-row poll says {polled['status']} and the Executions list says "
        f"{listed} for the same run"
    )


@pytest.mark.unit
def test_the_badge_rule_reads_nothing_but_the_run_record():
    """One mechanism of divergence, closed directly.

    Narrower than it may look, and the test above is what carries the property:
    the divergence actually shipped was an extra *argument*, which this
    assertion cannot see — measured, by reconstructing it. What this closes is
    the other route, a reach past the run record from inside the rule.
    ``_captured_config_of`` is the only such reach in this file; it is used for
    the API's ``evaluationDisabled`` field and for a document carrying no status
    at all, and must never be used for the badge.
    """
    with patch.object(index, "_captured_config_of") as captured:
        assert index._awaiting_metrics({"Status": "RUNNING"}, "RUNNING") is False
        assert index._awaiting_metrics({}, "COMPLETE") is True
        assert (
            index._awaiting_metrics(
                {"testRunResult": {"overallAccuracy": 0.5}}, "COMPLETE"
            )
            is False
        )
        assert (
            index._awaiting_metrics(
                {"Config": {"evaluation": {"enabled": False}}}, "COMPLETE"
            )
            is True
        )
        captured.assert_not_called()


@pytest.mark.unit
def test_the_completed_count_matches_what_the_status_loop_calls_completed():
    """The aborted-run path counts documents separately, and used to count only
    EvaluationStatus=COMPLETED — reporting 0 of 5 completed for a run whose
    documents all finished with no ground truth or with evaluation off, while the
    status loop counted the same documents as completed."""
    files = ["a.pdf", "b.pdf", "c.pdf", "d.pdf", "e.pdf"]
    statuses = ["COMPLETED", "NO_BASELINE", "DISABLED", "FAILED", "RUNNING"]
    mock_client = Mock()
    mock_client.batch_get_items.return_value = [
        {"EvaluationStatus": status} for status in statuses
    ]
    mock_table = Mock()
    mock_table.table_name = "tracking"

    with patch.object(index, "DynamoDBClient", return_value=mock_client):
        counted = index._count_completed_documents(mock_table, "run", files)

    # The three settled states, and neither the failure nor the one in flight.
    assert counted == 3


@pytest.mark.unit
def test_the_results_page_is_told_evaluation_was_disabled():
    """So it can say which of the two reasons for having no metrics applies.

    The generic message blames a test set with no published ground truth, which
    is the wrong cause here — the ground truth is there and evaluation was switched
    off in the configuration profile, which is a different screen to go and fix.
    """
    run_id = "off-run"
    mock_table = Mock()
    mock_table.get_item.return_value = {
        "Item": {
            "PK": f"testrun#{run_id}",
            "SK": "metadata",
            "Status": "COMPLETE",
            "FilesCount": 2,
            "CompletedFiles": 2,
            "FailedFiles": 0,
            "Config": {"evaluation": {"enabled": False}},
            "testRunResult": {
                "overallAccuracy": None,
                "weightedOverallScores": {},
                "splitClassificationMetrics": {},
                "confusionMatrix": {},
                "fieldMetrics": {},
                "gradedPacketMetrics": {},
                "excludedDocumentCount": 0,
                "classificationErrors": {},
                "totalCost": 1.25,
            },
        }
    }

    with (
        patch.dict(
            os.environ,
            {
                "TRACKING_TABLE": "tracking",
                "TEST_RESULT_CACHE_UPDATE_QUEUE_URL": "https://sqs.test/q",
            },
        ),
        patch.object(index.dynamodb, "Table", return_value=mock_table),
        patch.object(index, "sqs", Mock()),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        result = index.get_test_results(run_id)

    assert result["evaluationDisabled"] is True
    assert result["isDraftLabeling"] is False
    # The cost is real money and is reported either way.
    assert result["totalCost"] == 1.25


@pytest.mark.unit
def test_both_readers_of_an_evaluation_status_agree():
    """Two Lambdas read a document's EvaluationStatus, and both have a default
    that waits.

    The run-status resolver treats an unclassified value as in-flight, which pins
    a run at EVALUATING; the abort resolver treats one as non-terminal, which
    makes it wait out its whole polling budget on a document that finished. The
    same omission therefore shows up twice, with two different symptoms, which is
    how DISABLED and TIMED_OUT came to be missing from both. So the two
    classifications are compared directly: whatever this resolver calls settled or
    unsuccessful, the abort resolver must call terminal.
    """
    abort_path = os.path.join(
        os.path.dirname(__file__),
        *([os.pardir] * 4),
        "nested",
        "api-resolvers",
        "src",
        "lambda",
        "abort_test_runs",
        "index.py",
    )
    with patch("boto3.resource"), patch("boto3.client"):
        abort_spec = importlib.util.spec_from_file_location(
            "abort_test_runs_index", abort_path
        )
        assert abort_spec is not None and abort_spec.loader is not None
        abort_index = importlib.util.module_from_spec(abort_spec)
        abort_spec.loader.exec_module(abort_index)

    terminal_here = index._EVAL_STATUS_SETTLED | index._EVAL_STATUS_UNSUCCESSFUL
    assert terminal_here == abort_index.TERMINAL_EVALUATION_STATUSES

    # And neither of them calls the one in-flight status terminal.
    assert not (index._EVAL_STATUS_IN_FLIGHT & terminal_here)
    assert not (index._EVAL_STATUS_IN_FLIGHT & abort_index.TERMINAL_EVALUATION_STATUSES)


@pytest.mark.unit
@pytest.mark.parametrize(
    "promoted_status", ["BASELINE_COPYING", "BASELINE_AVAILABLE", "BASELINE_ERROR"]
)
def test_promoting_a_document_to_a_baseline_does_not_hold_its_run(promoted_status):
    """A run must not be held by an action taken on it after it finished.

    Promoting a document to an evaluation baseline overwrites the same attribute
    the run's status is derived from, so a run containing a promoted document hit
    the unrecognised-status branch and sat at EVALUATING. ``BASELINE_COPYING`` is
    the one worth being explicit about: it names work in progress, but the copy
    is an async Lambda whose terminal write is best-effort, so an invocation that
    never lands leaves the attribute there with nothing to reconcile it — an
    unbounded wait for something that tells the run nothing either way.
    """
    files = ["a.pdf", "b.pdf"]
    table = _run_table(
        "promoted-run", files, ["COMPLETED", promoted_status], stored_status="RUNNING"
    )
    result = _status_of("promoted-run", table)

    assert table.metadata["Status"] == "COMPLETE"
    assert result["evaluatingFiles"] == 0


@pytest.mark.unit
def test_a_promoted_document_stops_counting_as_a_failed_file():
    """Pinned because it is a real misreport, not because it is right.

    A promotion overwrites the evaluation outcome, so a document whose
    evaluation FAILED and which is then promoted can no longer be told apart
    from one that succeeded: the run moves from PARTIAL_COMPLETE to COMPLETE
    with no failed files, while its cached metrics still cover only the
    documents that were scored. Separating the two needs a second attribute, so
    the alternative on offer is not better accounting but an unbounded wait —
    which is what the run did before #1330. Asserted so the trade-off is visible
    here rather than discovered in a run's figures.
    """
    files = ["a.pdf", "b.pdf", "c.pdf"]
    failed = _run_table("still-failed", files, ["COMPLETED", "FAILED", "COMPLETED"])
    assert _status_of("still-failed", failed)["failedFiles"] == 1
    assert failed.metadata["Status"] == "PARTIAL_COMPLETE"

    promoted = _run_table(
        "promoted-away", files, ["COMPLETED", "BASELINE_AVAILABLE", "COMPLETED"]
    )
    result = _status_of("promoted-away", promoted)

    assert result["failedFiles"] == 0
    assert promoted.metadata["Status"] == "COMPLETE"


# ---------------------------------------------------------------------------
# A run's reported figures come from its own documents only
#
# The usage and evaluation lake is keyed by document_id, and a document can be
# stored under the run's folder by anyone who may upload. The run's documents are
# the ones its own record lists, so the queries are bounded by that list rather
# than by a key prefix.
# ---------------------------------------------------------------------------


class _RunRecordTable:
    def __init__(self, files):
        self.files = files
        self.calls = []

    def get_item(self, **kwargs):
        self.calls.append(kwargs)
        if self.files is None:
            return {}
        return {"Item": {"Files": self.files}}


@pytest.mark.unit
def test_member_document_ids_come_from_the_runs_files_list():
    table = _RunRecordTable(["b.pdf", "a.pdf", "a.pdf"])
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=table),
    ):
        ids = index._test_run_member_document_ids("run-1")
    assert ids == ["run-1/a.pdf", "run-1/b.pdf"]
    assert table.calls[0]["Key"] == {"PK": "testrun#run-1", "SK": "metadata"}


@pytest.mark.unit
@pytest.mark.parametrize("files", [None, []])
def test_a_run_with_no_documents_queries_nothing(files):
    table = _RunRecordTable(files)
    with (
        patch.dict(
            os.environ,
            {"ATHENA_DATABASE": "idp1-reporting-db", "TRACKING_TABLE": "tracking"},
        ),
        patch.object(index.dynamodb, "Table", return_value=table),
        patch.object(index, "_execute_athena_query") as execute,
        patch.object(index, "_lookup_test_run_completed_at", return_value=None),
    ):
        cost = index._get_cost_data_from_athena("run-1")
        evaluation = index._get_evaluation_metrics_from_athena("run-1")
    execute.assert_not_called()
    assert cost == {"total_cost": 0, "cost_breakdown": {}}
    assert evaluation == {}


@pytest.mark.unit
def test_the_run_queries_name_only_the_runs_documents():
    """Every statement carries the IN list of the run's own documents."""
    captured = []
    table = _RunRecordTable(["a.pdf"])
    with (
        patch.dict(
            os.environ,
            {"ATHENA_DATABASE": "idp1-reporting-db", "TRACKING_TABLE": "tracking"},
        ),
        patch.object(index.dynamodb, "Table", return_value=table),
        patch.object(
            index,
            "_execute_athena_query",
            side_effect=lambda q, d: (
                captured.append(q)
                or ([{"total_pages": 1}] if "document_evaluations" in q else [])
            ),
        ),
        patch.object(index, "_lookup_test_run_completed_at", return_value=None),
    ):
        index._get_cost_data_from_athena("run-1")
        index._get_evaluation_metrics_from_athena("run-1")
    # The cost query, the evaluation query and the confidence query.
    assert len(captured) == 3
    for query in captured:
        assert "document_id IN ('run-1/a.pdf')" in query


@pytest.mark.unit
def test_member_ids_are_escaped_as_literals():
    assert index._member_id_chunks(["run/it's.pdf"]) == ["'run/it''s.pdf'"]


@pytest.mark.unit
def test_a_long_member_list_is_split_and_the_partial_aggregates_combine(monkeypatch):
    """Two chunks must report what one statement over both would: sums add, and
    the unit-cost average is weighted by how many rows each chunk averaged."""
    monkeypatch.setattr(index, "_MEMBER_ID_LIST_MAX_BYTES", 20)
    ids = ["run-1/a.pdf", "run-1/b.pdf"]
    assert len(index._member_id_chunks(ids)) == 2

    def row(value, unit_cost_sum, unit_cost_count, cost):
        return [
            {
                "context": "Extraction",
                "service_api": "bedrock/m",
                "unit": "tokens",
                "total_value": value,
                "unit_cost_sum": unit_cost_sum,
                "unit_cost_count": unit_cost_count,
                "total_estimated_cost": cost,
            }
        ]

    rows = iter([row(10.0, 3.0, 3, 1.5), row(5.0, 5.0, 1, 0.5)])
    with (
        patch.dict(os.environ, {"ATHENA_DATABASE": "idp1-reporting-db"}),
        patch.object(index, "_test_run_member_document_ids", return_value=ids),
        patch.object(
            index, "_execute_athena_query", side_effect=lambda q, d: next(rows)
        ),
        patch.object(index, "_lookup_test_run_completed_at", return_value=None),
    ):
        result = index._get_cost_data_from_athena("run-1")

    entry = result["cost_breakdown"]["Extraction"]["bedrock/m_tokens"]
    assert entry["value"] == 15.0
    assert entry["unit_cost"] == 2.0  # (3.0 + 5.0) / (3 + 1)
    assert entry["estimated_cost"] == 2.0
    assert result["total_cost"] == 2.0


# --- Cached metrics larger than one DynamoDB item (#2663) -------------------


class _SizeLimitedTable:
    """A tracking table holding one metadata item that refuses, as DynamoDB does,
    any update leaving that item over ``limit`` bytes.

    Applies the ``SET a = :x, b = :y REMOVE c, d`` expressions the cache writer
    issues, and sizes the item by its JSON length (binary values by their byte
    length), which is close enough to DynamoDB's own accounting to tell an
    item of per-field detail from one of headline figures.
    """

    def __init__(self, item, limit):
        self.item = dict(item)
        self.limit = limit
        self.calls = []

    @staticmethod
    def _size(item):
        total = 0
        for name, value in item.items():
            total += len(name)
            if isinstance(value, (bytes, bytearray)):
                total += len(value)
            else:
                total += len(json.dumps(value, default=str))
        return total

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues):
        from botocore.exceptions import ClientError

        self.calls.append(UpdateExpression)
        updated = dict(self.item)
        set_part, _, remove_part = UpdateExpression.partition(" REMOVE ")
        for clause in set_part.removeprefix("SET ").split(","):
            name, _, placeholder = clause.partition("=")
            updated[name.strip()] = ExpressionAttributeValues[placeholder.strip()]
        for name in remove_part.split(","):
            updated.pop(name.strip(), None)
        if self._size(updated) > self.limit:
            raise ClientError(
                {
                    "Error": {
                        "Code": "ValidationException",
                        "Message": (
                            "Item size to update has exceeded the maximum allowed size"
                        ),
                    }
                },
                "UpdateItem",
            )
        self.item = updated
        return {}

    def get_item(self, Key):
        return {"Item": dict(self.item)}


def _large_aggregation(field_count, document_count=2):
    """An aggregation whose per-field detail scales with ``field_count`` and
    whose per-document detail scales with ``document_count``."""
    fields = {
        f"Class{i // 50}.Field{i}": {
            "accuracy": 0.5 + (i % 7) / 20,
            "precision": 0.9,
            "recall": 0.8,
            "f1_score": 0.85,
            "tp": i % 11,
            "fp": 1,
            "fn": 2,
        }
        for i in range(field_count)
    }
    return {
        "overall_accuracy": 0.81,
        "weighted_overall_scores": {
            f"doc{i + 1}.pdf": 0.7 + (i % 3) / 10 for i in range(document_count)
        },
        "avg_weighted_overall_score": 0.8,
        "average_confidence": 0.66,
        "confidence_metrics": {"fields": {name: {"auroc": 0.7} for name in fields}},
        "accuracy_breakdown": {"precision": 0.9, "recall": 0.8},
        "confusion_matrix": {"tp": 10, "fp": 2},
        "field_metrics": fields,
        "total_cost": 12.5,
        "cost_breakdown": {"bedrock": {"total": 12.5}},
    }


def _cache_then_read(aggregation, limit):
    """Run the cache update for ``aggregation`` against a table of ``limit``
    bytes, then read the run back through ``get_test_results``."""
    test_run_id = "run-ebp"
    table = _SizeLimitedTable(
        _stale_cache_metadata(test_run_id, None) | {"TestRunId": test_run_id}, limit
    )
    table.item.pop("testRunResult")
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=table),
        patch.object(index, "_aggregate_test_run_metrics", return_value=aggregation),
        patch.object(index, "_get_test_run_config", return_value={}),
        patch.object(index, "_queue_cache_update") as queue,
    ):
        index.handle_cache_update_request(
            {"Records": [{"body": json.dumps({"testRunId": test_run_id})}]}, None
        )
        result = index.get_test_results(test_run_id)
    return table, result, queue


_HEADLINE = {
    "overallAccuracy": 0.81,
    "avgWeightedOverallScore": 0.8,
    "averageConfidence": 0.66,
    "totalCost": 12.5,
}


@pytest.mark.unit
def test_cached_metrics_that_fit_are_stored_inline_in_one_write():
    table, result, queue = _cache_then_read(_large_aggregation(20), 400_000)

    assert len(table.calls) == 1
    assert index._CACHE_DETAIL_ATTR not in table.item
    assert "Class0.Field0" in table.item["testRunResult"]["fieldMetrics"]
    for key, value in _HEADLINE.items():
        assert float(result[key]) == pytest.approx(value)
    queue.assert_not_called()


@pytest.mark.unit
def test_cached_metrics_over_the_item_limit_are_stored_compressed_and_read_back():
    """An ExtractBench Pro-sized run: the detail does not fit inline, does fit
    compressed, and reads back unchanged (#2663)."""
    aggregation = _large_aggregation(3000)
    inline_size = len(json.dumps(aggregation))
    limit = inline_size // 2
    assert limit < inline_size  # the inline write must be the one refused

    table, result, queue = _cache_then_read(aggregation, limit)

    assert len(table.calls) == 2
    assert index._CACHE_DETAIL_ATTR in table.item
    assert "fieldMetrics" not in table.item["testRunResult"]
    for key, value in _HEADLINE.items():
        assert float(result[key]) == pytest.approx(value)
    assert set(result["fieldMetrics"]) == set(aggregation["field_metrics"])
    assert float(result["fieldMetrics"]["Class0.Field1"]["accuracy"]) == pytest.approx(
        aggregation["field_metrics"]["Class0.Field1"]["accuracy"]
    )
    assert result["confidenceMetrics"]["fields"].keys() == (
        aggregation["confidence_metrics"]["fields"].keys()
    )
    assert result["costBreakdown"] == {"bedrock": {"total": Decimal("12.5")}}
    # Every key the staleness check reads is present after the merge, so the
    # read does not queue a recompute that would only repeat this write.
    queue.assert_not_called()
    # The run list and the sweeper read only whether a cache exists, through
    # small keys that stay inline.
    projected = _project(table.item, index._TEST_RUN_LIST_PROJECTION)
    assert index._build_test_run_list([projected])[0]["status"] == "COMPLETE"


@pytest.mark.unit
def test_cached_metrics_too_large_even_compressed_keep_the_headline_figures():
    table, result, queue = _cache_then_read(_large_aggregation(3000, 3000), 2_000)

    assert len(table.calls) == 1 + len(index._CACHE_OMISSION_STEPS)
    cached = table.item["testRunResult"]
    # Only the parts that held data are named; the aggregation has no split,
    # packet or classification-error data, so those three are not.
    assert cached[index._CACHE_OMITTED_KEY] == [
        "weightedOverallScores",
        "confidenceMetrics",
        "fieldMetrics",
        "costBreakdown",
    ]
    for key, value in _HEADLINE.items():
        assert float(result[key]) == pytest.approx(value)
    assert result["fieldMetrics"] == {}
    assert result["confidenceMetrics"] is None
    queue.assert_not_called()


@pytest.mark.unit
def test_only_the_per_field_maps_are_dropped_when_the_rest_still_fits():
    """Dropping detail is cumulative and starts with the per-field maps, so a
    run too large for its ``fieldMetrics`` still keeps its per-document scores
    and cost breakdown."""
    aggregation = _large_aggregation(3000)
    # Room for the headline, the per-document scores and the compressed
    # confidence buckets, but not for fieldMetrics as well.
    without_fields = dict(aggregation, field_metrics={})
    inline, _, _ = _cache_then_read(without_fields, 10_000_000)
    compressed, _, _ = _cache_then_read(
        without_fields, _SizeLimitedTable._size(inline.item) - 1
    )
    assert index._CACHE_DETAIL_ATTR in compressed.item
    table, result, _ = _cache_then_read(
        aggregation, _SizeLimitedTable._size(compressed.item) + 100
    )

    assert table.item["testRunResult"][index._CACHE_OMITTED_KEY] == ["fieldMetrics"]
    assert result["fieldMetrics"] == {}
    assert len(result["confidenceMetrics"]["fields"]) == 3000
    assert set(result["weightedOverallScores"]) == {"doc1.pdf", "doc2.pdf"}
    assert result["costBreakdown"] == {"bedrock": {"total": Decimal("12.5")}}


@pytest.mark.unit
def test_a_later_inline_write_removes_a_stale_compressed_detail():
    """A recompute that fits inline must not be overridden on read by the
    compressed detail an earlier, larger aggregation left behind."""
    table, _, _ = _cache_then_read(_large_aggregation(3000), 60_000)
    assert index._CACHE_DETAIL_ATTR in table.item
    table.limit = 10_000_000

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=table),
        patch.object(
            index, "_aggregate_test_run_metrics", return_value=_large_aggregation(5)
        ),
        patch.object(index, "_get_test_run_config", return_value={}),
    ):
        index.handle_cache_update_request(
            {"Records": [{"body": json.dumps({"testRunId": "run-ebp"})}]}, None
        )
        result = index.get_test_results("run-ebp")

    assert index._CACHE_DETAIL_ATTR not in table.item
    assert len(result["fieldMetrics"]) == 5


@pytest.mark.unit
def test_a_write_refused_for_another_reason_is_not_retried_in_a_smaller_form():
    from botocore.exceptions import ClientError

    table = Mock()
    table.update_item.side_effect = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
        "UpdateItem",
    )
    with pytest.raises(ClientError):
        index._write_cached_metrics(table, "run-1", {"overallAccuracy": 0.5})
    assert table.update_item.call_count == 1


@pytest.mark.unit
def test_cached_detail_is_bounded_by_the_cached_detail_ceiling():
    """The item limit bounds only the compressed bytes. Detail that fits the
    item compressed but is over ``_CACHE_DETAIL_MAX_BYTES`` uncompressed is
    dropped like detail that does not fit. This bounds what the cache holds, not
    a reply; replies are fitted separately (``_fit_comparison_to_budget``)."""
    aggregation = _large_aggregation(3000)
    with patch.object(index, "_CACHE_DETAIL_MAX_BYTES", 100_000):
        table, result, _ = _cache_then_read(aggregation, 300_000)

    detail = gzip.decompress(bytes(table.item[index._CACHE_DETAIL_ATTR]))
    assert len(detail) <= 100_000
    assert table.item["testRunResult"][index._CACHE_OMITTED_KEY]
    assert float(result["overallAccuracy"]) == pytest.approx(0.81)


@pytest.mark.unit
def test_an_unreadable_detail_blob_keeps_the_headline_figures():
    table, _, _ = _cache_then_read(_large_aggregation(3000), 60_000)
    table.item[index._CACHE_DETAIL_ATTR] = b"not gzip"

    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=table),
        patch.object(index, "_get_test_run_config", return_value={}),
        patch.object(index, "_queue_cache_update") as queue,
    ):
        result = index.get_test_results("run-ebp")

    assert float(result["overallAccuracy"]) == pytest.approx(0.81)
    assert float(result["totalCost"]) == pytest.approx(12.5)
    assert result["fieldMetrics"] == {}
    assert result["confidenceMetrics"] is None
    queue.assert_not_called()


@pytest.mark.unit
def test_a_record_too_large_even_for_the_headline_is_reported_as_not_retryable(
    caplog,
):
    test_run_id = "run-full"
    table = _SizeLimitedTable(
        _stale_cache_metadata(test_run_id, None) | {"TestRunId": test_run_id}, 10
    )
    table.item.pop("testRunResult")

    with pytest.raises(ValueError):
        index._write_cached_metrics(
            table, test_run_id, {"overallAccuracy": 0.5, "totalCost": 1.0}
        )

    assert len(table.calls) == 1 + len(index._CACHE_OMISSION_STEPS)
    assert "testRunResult" not in table.item
    assert "not retryable" in caplog.text


@pytest.mark.unit
def test_get_test_results_names_the_detail_a_cache_write_dropped():
    """The results page says which panels are empty because their metrics were
    not stored (#2687), so ``getTestRun`` returns their names."""
    _, result, _ = _cache_then_read(_large_aggregation(3000, 3000), 2_000)
    assert result["omittedDetail"] == [
        "weightedOverallScores",
        "confidenceMetrics",
        "fieldMetrics",
        "costBreakdown",
    ]

    _, result, _ = _cache_then_read(_large_aggregation(20), 400_000)
    assert result["omittedDetail"] == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("stored", "returned"),
    [
        (None, []),
        ("fieldMetrics", []),
        (["fieldMetrics", "notADetailKey"], ["fieldMetrics"]),
        (["costBreakdown", "fieldMetrics"], ["fieldMetrics", "costBreakdown"]),
    ],
)
def test_omitted_detail_returns_only_known_names_in_storage_order(stored, returned):
    cached = {} if stored is None else {index._CACHE_OMITTED_KEY: stored}
    assert index._omitted_detail(cached) == returned


@pytest.mark.unit
def test_a_dropped_part_that_held_no_data_is_not_named():
    """A part the aggregation left empty was not lost, so the notice must not
    say it could not be stored (#2687)."""
    aggregation = dict(
        _large_aggregation(3000, 3000),
        split_classification_metrics={"page_level_accuracy": 0.9},
        graded_packet_metrics={},
        classification_errors={},
    )
    table, result, _ = _cache_then_read(aggregation, 2_000)

    named = table.item["testRunResult"][index._CACHE_OMITTED_KEY]
    assert "splitClassificationMetrics" in named
    assert "gradedPacketMetrics" not in named
    assert "classificationErrors" not in named
    assert result["omittedDetail"] == named


@pytest.mark.unit
def test_detail_the_size_of_a_full_extractbench_pro_run_is_kept_whole():
    """A full ExtractBench Pro run's detail is about 2.4 MB uncompressed and
    compresses to a small fraction of the item; the cached-detail ceiling must not
    drop it (#2687)."""
    aggregation = _large_aggregation(13_500)
    size = len(json.dumps(aggregation["field_metrics"])) + len(
        json.dumps(aggregation["confidence_metrics"])
    )
    assert 2_000_000 < size < index._CACHE_DETAIL_MAX_BYTES

    table, result, _ = _cache_then_read(aggregation, 400_000)

    assert index._CACHE_OMITTED_KEY not in table.item["testRunResult"]
    assert len(result["fieldMetrics"]) == 13_500


@pytest.mark.unit
def test_the_log_names_the_cached_detail_ceiling_when_it_caused_the_drop(caplog):
    with patch.object(index, "_CACHE_DETAIL_MAX_BYTES", 100_000):
        _cache_then_read(_large_aggregation(3000), 300_000)

    line = next(
        r.getMessage() for r in caplog.records if "cached without" in r.getMessage()
    )
    assert "to stay within the cached-detail ceiling;" in line
    assert "DynamoDB" not in line


@pytest.mark.unit
def test_the_log_names_the_item_limit_when_it_caused_the_drop(caplog):
    aggregation = _large_aggregation(3000)
    without_fields = dict(aggregation, field_metrics={})
    inline, _, _ = _cache_then_read(without_fields, 10_000_000)
    compressed, _, _ = _cache_then_read(
        without_fields, _SizeLimitedTable._size(inline.item) - 1
    )
    caplog.clear()
    _cache_then_read(aggregation, _SizeLimitedTable._size(compressed.item) + 100)

    line = next(
        r.getMessage() for r in caplog.records if "cached without" in r.getMessage()
    )
    assert "to stay within the DynamoDB item limit;" in line
    assert "cached-detail ceiling" not in line


# --- compareTestRuns returns every run in one response (#2687) ---------------


def _compared_run(run_id, field_count, config_bytes=0):
    fields = {
        f"Class.Field{i}": {"accuracy": 0.5, "tp": i % 7} for i in range(field_count)
    }
    return {
        "testRunId": run_id,
        "overallAccuracy": 0.8,
        "totalCost": 10.0,
        "fieldMetrics": fields,
        "confidenceMetrics": {"fields": {name: {"auroc": 0.7} for name in fields}},
        "weightedOverallScores": {"a.pdf": 0.9},
        "config": {"classes": ["x" * config_bytes]} if config_bytes else {},
    }


def _compare(runs):
    by_id = {run["testRunId"]: run for run in runs}
    with (
        patch.object(
            index, "get_test_results", side_effect=lambda rid, **_: by_id[rid]
        ),
        patch.object(index, "_get_test_run_config", return_value={}),
        patch.object(index, "_load_sample_attribute_methods", return_value={}),
    ):
        return index.compare_test_runs(list(by_id))


@pytest.mark.unit
def test_a_comparison_never_carries_the_runs_configurations_twice():
    out = _compare([_compared_run("r1", 5, 50_000), _compared_run("r2", 5, 50_000)])

    assert all("config" not in out["metrics"][rid] for rid in ("r1", "r2"))
    assert len(out["metrics"]["r1"]["fieldMetrics"]) == 5


@pytest.mark.unit
def test_a_comparison_over_the_budget_drops_the_largest_field_metrics_first():
    runs = [_compared_run("big", 4000), _compared_run("small", 50)]
    # A budget that holds both runs once the big one's field metrics are gone, and
    # not before.
    after = [
        dict(runs[0], fieldMetrics={}, omittedDetail=["fieldMetrics"], config=None),
        dict(runs[1], config=None),
    ]
    for run in after:
        run.pop("config")
    budget = index._wire_size(after) + 100
    assert index._wire_size([dict(r, config=None) for r in runs]) > budget

    with patch.object(index, "_COMPARE_METRICS_BUDGET_BYTES", budget):
        out = _compare(runs)

    big, small = out["metrics"]["big"], out["metrics"]["small"]
    assert big["fieldMetrics"] == {}
    assert "fieldMetrics" in big["omittedDetail"]
    assert len(small["fieldMetrics"]) == 50
    assert "omittedDetail" not in small
    assert big["overallAccuracy"] == 0.8


def _captured_config(compact_bytes):
    """A captured configuration of about ``compact_bytes``, shaped like a real one
    (a list of class schemas), so its quotes cost what a real one's do when the
    reply is escaped."""
    entry = {
        "$id": "class_00000",
        "description": "A document class.",
        "properties": {"field": {"type": "string", "description": "A field."}},
    }
    count = compact_bytes // index._compact_size(entry)
    return {"classes": [dict(entry, **{"$id": f"class_{i:05d}"}) for i in range(count)]}


def _full_extractbench_pro_run(run_id):
    """A run the size of a full ExtractBench Pro run: about 2.3 MB of compact
    per-field detail, as measured on one, and its 1.9 MB captured configuration."""
    a = _large_aggregation(16_500)
    run = {
        "testRunId": run_id,
        "overallAccuracy": a["overall_accuracy"],
        "totalCost": a["total_cost"],
        "fieldMetrics": a["field_metrics"],
        "confidenceMetrics": a["confidence_metrics"],
        "weightedOverallScores": a["weighted_overall_scores"],
        "config": _captured_config(1_900_000),
    }
    detail = index._compact_size([run["fieldMetrics"], run["confidenceMetrics"]])
    assert 2_200_000 < detail < 2_500_000, detail
    return run


def _get_test_run(run, **extra_arguments):
    """``getTestRun`` through the handler, with ``get_test_results`` standing in
    for the run's record: it honours ``include_config`` as the real one does, by
    leaving ``config`` out, so a test of the default reply cannot pass on a
    ``config`` the handler forgot to ask not to read."""
    arguments = {"testRunId": "r1", **extra_arguments}
    event = {"info": {"fieldName": "getTestRun"}, "arguments": arguments}

    def results(_test_run_id, *, include_config=True, **_):
        return (
            run if include_config else {k: v for k, v in run.items() if k != "config"}
        )

    with (
        patch.object(index, "get_test_results", side_effect=results) as fetch,
        patch.object(index, "_caller_scope", return_value=None),
        patch.object(index, "_assert_runs_in_scope"),
    ):
        reply = index.handler(event, None)
    _get_test_run.include_config = fetch.call_args.kwargs.get("include_config", True)
    return reply


@pytest.mark.unit
def test_a_full_extractbench_pro_run_is_returned_whole_with_its_configuration():
    result = _get_test_run(_full_extractbench_pro_run("r1"), includeConfig=True)

    assert len(result["fieldMetrics"]) == 16_500
    assert "omittedDetail" not in result
    assert result["config"]["classes"]
    assert index._wire_size([result]) <= index._TEST_RUN_RESPONSE_BUDGET_BYTES


@pytest.mark.unit
@pytest.mark.parametrize(
    "extra",
    [{}, {"includeConfig": False}, {"includeConfig": None}, {"includeConfig": "true"}],
)
def test_get_test_run_returns_no_configuration_unless_asked_for(extra):
    """#2701: the captured configuration is most of a large profile's reply, so
    ``getTestRun`` neither returns nor reads it unless ``includeConfig`` is a
    literal ``true``."""
    result = _get_test_run(_full_extractbench_pro_run("r1"), **extra)

    assert "config" not in result
    assert _get_test_run.include_config is False


@pytest.mark.unit
@pytest.mark.parametrize("include_config", [True, False])
def test_get_test_results_reads_the_configuration_only_when_asked(include_config):
    """The record-level half of #2701: ``include_config=False`` leaves ``config``
    out and does not decompress it, while the default, which a comparison relies
    on, still carries it."""
    table, _, _ = _cache_then_read(_large_aggregation(5), 400_000)
    with (
        patch.dict(os.environ, {"TRACKING_TABLE": "tracking"}),
        patch.object(index.dynamodb, "Table", return_value=table),
        patch.object(
            index, "_get_test_run_config", return_value={"Config": {"a": 1}}
        ) as read_config,
        patch.object(index, "_queue_cache_update"),
    ):
        result = index.get_test_results("run-ebp", include_config=include_config)

    assert len(result["fieldMetrics"]) == 5
    if include_config:
        assert result["config"] == {"Config": {"a": 1}}
        read_config.assert_called_once_with("run-ebp")
    else:
        assert "config" not in result
        read_config.assert_not_called()


@pytest.mark.unit
def test_without_the_configuration_a_large_profile_keeps_its_detail():
    """The case #2701 is about: detail and configuration together are over the
    response limit, so with the configuration the reply sheds field metrics, and
    without it the same run is returned whole."""
    run = _full_extractbench_pro_run("r1")
    run["config"] = _captured_config(4_000_000)

    result = _get_test_run(run)

    assert len(result["fieldMetrics"]) == 16_500
    assert "omittedDetail" not in result
    assert "config" not in result
    assert index._wire_size([result]) <= index._TEST_RUN_RESPONSE_BUDGET_BYTES


@pytest.mark.unit
def test_get_test_run_keeps_the_configuration_and_bounds_the_detail():
    """When asked for ``config`` (the results page's configuration export),
    ``getTestRun`` keeps it and drops per-field detail instead when the reply
    would be over the response limit."""
    run = _full_extractbench_pro_run("r1")
    run["config"] = _captured_config(4_000_000)

    result = _get_test_run(run, includeConfig=True)

    assert len(result["config"]["classes"]) == len(run["config"]["classes"])
    assert result["fieldMetrics"] == {}
    assert result["omittedDetail"] == ["fieldMetrics"]
    assert index._wire_size([result]) <= index._TEST_RUN_RESPONSE_BUDGET_BYTES


@pytest.mark.unit
def test_a_comparison_of_two_full_extractbench_pro_runs_drops_one_runs_field_metrics():
    """Two such runs do not fit one reply whole: measured as the dispatcher sends
    it, the comparison keeps one run's field metrics and names the other's as
    omitted."""
    out = _compare([_full_extractbench_pro_run("r1"), _full_extractbench_pro_run("r2")])

    metrics = [v for k, v in out["metrics"].items() if not k.startswith("_")]
    assert index._wire_size(metrics) <= index._COMPARE_METRICS_BUDGET_BYTES
    kept = [m for m in metrics if m["fieldMetrics"]]
    shed = [m for m in metrics if not m["fieldMetrics"]]
    assert len(kept) == 1 and len(shed) == 1
    assert shed[0]["omittedDetail"] == ["fieldMetrics"]
    assert "omittedDetail" not in kept[0]
    assert shed[0]["comparisonOmittedDetail"] == ["fieldMetrics"]
    assert "comparisonOmittedDetail" not in kept[0]


@pytest.mark.unit
def test_a_comparison_names_apart_what_it_left_out_and_what_was_never_stored():
    """The comparison view says a part it left out is on the run's results page,
    which is true only of parts still in the run's record, so the reply names those
    separately from the parts the record never stored (#2713)."""
    never_stored = dict(
        _full_extractbench_pro_run("r1"),
        costBreakdown={},
        omittedDetail=["costBreakdown"],
    )
    out = _compare([never_stored, _full_extractbench_pro_run("r2")])

    runs = {k: v for k, v in out["metrics"].items() if not k.startswith("_")}
    shed = [m for m in runs.values() if "comparisonOmittedDetail" in m]
    assert len(shed) == 1
    assert shed[0]["comparisonOmittedDetail"] == ["fieldMetrics"]
    assert "costBreakdown" in runs["r1"]["omittedDetail"]
    assert "costBreakdown" not in runs["r1"].get("comparisonOmittedDetail", [])


@pytest.mark.unit
def test_a_comparison_does_not_promise_detail_the_results_page_also_leaves_out():
    """A run whose detail alone is over the ``getTestRun`` budget loses its field
    metrics on its results page too, so the comparison must not name them as
    shown there (#2713). The page budget is lowered below a full ExtractBench Pro
    run's detail so both runs are that case, whichever the comparison sheds."""
    runs = [_full_extractbench_pro_run("r1"), _full_extractbench_pro_run("r2")]
    with patch.object(index, "_TEST_RUN_RESPONSE_BUDGET_BYTES", 2_000_000):
        for run in runs:
            page = _get_test_run(dict(run))
            assert page["omittedDetail"] == ["fieldMetrics"]

        out = _compare(runs)

    metrics = [v for k, v in out["metrics"].items() if not k.startswith("_")]
    shed = [m for m in metrics if not m["fieldMetrics"]]
    assert len(shed) == 1
    assert shed[0]["omittedDetail"] == ["fieldMetrics"]
    assert all("comparisonOmittedDetail" not in m for m in metrics)


@pytest.mark.unit
def test_a_comparison_predicts_the_results_page_without_the_configuration():
    """The results page loads ``getTestRun`` without the captured configuration
    (#2701), so a configuration that would crowd the detail out of a reply that
    carried it does not: the comparison names the field metrics it left out as
    shown on the run's results page."""
    runs = [_full_extractbench_pro_run("r1"), _full_extractbench_pro_run("r2")]
    for run in runs:
        run["config"] = _captured_config(4_000_000)
        page = _get_test_run(dict(run))
        assert "omittedDetail" not in page
        with_config = _get_test_run(dict(run), includeConfig=True)
        assert with_config["omittedDetail"] == ["fieldMetrics"]

    out = _compare(runs)

    metrics = [v for k, v in out["metrics"].items() if not k.startswith("_")]
    shed = [m for m in metrics if not m["fieldMetrics"]]
    assert len(shed) == 1
    assert shed[0]["comparisonOmittedDetail"] == ["fieldMetrics"]


@pytest.mark.unit
def test_the_results_page_budget_is_not_below_the_comparisons():
    """A run's results page cannot lack a part the comparison still shows only
    because ``getTestRun`` fits one run into at least the budget a comparison
    fits all of its runs into. Below it, a run between the two sizes would keep
    its field metrics in the comparison, with no notice there, while its own
    results page dropped them. The grid test below measures the consequence at
    scaled budgets; this pins the relation between the real ones."""
    assert index._TEST_RUN_RESPONSE_BUDGET_BYTES >= index._COMPARE_METRICS_BUDGET_BYTES


# Entry counts of each sheddable map, chosen so that at budgets scaled down by
# ``_BUDGET_SCALE`` some runs fit their results page whole, some lose their field
# metrics there, and some lose their confidence metrics too.
_RUN_SHAPES = {
    "tiny": (20, 20, 20),
    "medium": (400, 200, 200),
    "field_heavy": (1000, 200, 100),
    "confidence_heavy": (600, 1200, 100),
    "all_heavy": (1000, 1000, 1500),
    "scores_heavy": (100, 100, 2500),
}
_BUDGET_SCALE = 100


def _shaped_run(run_id, shape, config_bytes, never_stored):
    fields, confidence, documents = _RUN_SHAPES[shape]
    run = {
        "testRunId": run_id,
        "overallAccuracy": 0.8,
        "totalCost": 10.0,
        "fieldMetrics": {
            f"Class.Field{i}": {"accuracy": 0.5, "tp": i % 7} for i in range(fields)
        },
        "confidenceMetrics": {
            "fields": {f"Class.Field{i}": {"auroc": 0.7} for i in range(confidence)}
        },
        "weightedOverallScores": {f"doc{i}.pdf": 0.9 for i in range(documents)},
        "costBreakdown": {"ocr": {"pages": {"value": 1}}},
        "config": {"classes": ["x" * config_bytes]} if config_bytes else {},
    }
    if never_stored:
        run["costBreakdown"] = {}
        run["omittedDetail"] = ["costBreakdown"]
    return run


def _comparison_grid():
    shapes = sorted(_RUN_SHAPES)
    for i, first in enumerate(shapes):
        for second in shapes[i:]:
            for config_bytes in (0, 30_000):
                yield [
                    (first, config_bytes, False),
                    (second, config_bytes, first == second),
                ]
    yield [("field_heavy", 0, False), ("confidence_heavy", 0, False), ("tiny", 0, True)]
    yield [("all_heavy", 30_000, False), ("all_heavy", 0, False), ("medium", 0, False)]


@pytest.mark.unit
def test_the_comparison_notice_states_what_each_results_page_shows():
    """For every run of a comparison, what the comparison view says about a part it
    lacks must match what the run's own results page does: a part named in
    ``comparisonOmittedDetail`` (the "the run's results page shows it" line) is
    one ``getTestRun`` returns with its data, and every part ``getTestRun`` leaves
    out is in the comparison's ``omittedDetail`` too, so the comparison never shows
    a part the page lacks without saying so (#2713, after #2701).

    The page is measured through the ``getTestRun`` handler, independently of the
    prediction ``compare_test_runs`` makes. Both budgets are scaled down by the
    same factor, so the relation between them is the real one and the runs stay
    small; ``test_the_results_page_budget_is_not_below_the_comparisons`` pins that
    relation. The counters assert the grid reaches each case it exists for."""
    page_budget = index._TEST_RUN_RESPONSE_BUDGET_BYTES // _BUDGET_SCALE
    compare_budget = index._COMPARE_METRICS_BUDGET_BYTES // _BUDGET_SCALE
    reached = {"shown_on_page": 0, "page_lacks": 0, "comparison_dropped_confidence": 0}

    with (
        patch.object(index, "_TEST_RUN_RESPONSE_BUDGET_BYTES", page_budget),
        patch.object(index, "_COMPARE_METRICS_BUDGET_BYTES", compare_budget),
    ):
        for spec in _comparison_grid():

            def build(spec=spec):
                return [
                    _shaped_run(f"r{n}", shape, config_bytes, never_stored)
                    for n, (shape, config_bytes, never_stored) in enumerate(spec)
                ]

            pages = {run["testRunId"]: _get_test_run(run) for run in build()}
            originals = {run["testRunId"]: run for run in build()}
            out = _compare(build())

            for run_id, page in pages.items():
                shown = out["metrics"][run_id]
                page_lacks = set(page.get("omittedDetail") or [])
                compared_lacks = set(shown.get("omittedDetail") or [])
                said_on_page = set(shown.get("comparisonOmittedDetail") or [])
                context = (spec, run_id, page_lacks, compared_lacks, said_on_page)

                assert page_lacks <= compared_lacks, context
                assert said_on_page == compared_lacks - page_lacks, context
                for key in said_on_page:
                    assert page[key] == originals[run_id][key], context
                for key in index._COMPARE_SHEDDABLE_KEYS:
                    if key not in compared_lacks:
                        assert shown[key] == originals[run_id][key], context

                reached["shown_on_page"] += bool(said_on_page)
                reached["page_lacks"] += bool(page_lacks - {"costBreakdown"})
                reached["comparison_dropped_confidence"] += (
                    "confidenceMetrics" in compared_lacks
                )

    assert all(reached.values()), reached


@pytest.mark.unit
def test_get_test_run_and_the_comparison_fit_a_run_through_one_function():
    """The comparison predicts the results page by calling the function the
    ``getTestRun`` branch calls; a second spelling of that fit could drift."""
    run = _compared_run("r1", 5)
    with patch.object(index, "_fit_test_run_reply") as fit:
        _get_test_run(run)
    fit.assert_called_once()


@pytest.mark.unit
def test_a_comparison_that_fits_names_nothing_as_left_out():
    stored_without = dict(
        _compared_run("r1", 5), fieldMetrics={}, omittedDetail=["fieldMetrics"]
    )
    out = _compare([stored_without, _compared_run("r2", 5)])

    assert out["metrics"]["r1"]["omittedDetail"] == ["fieldMetrics"]
    assert all(
        "comparisonOmittedDetail" not in out["metrics"][rid] for rid in ("r1", "r2")
    )


@pytest.mark.unit
def test_the_wire_size_is_what_the_dispatcher_sends():
    """Measured, not estimated: the dispatcher's body is ``json.dumps`` of the
    payload, and the Lambda runtime serialises the reply holding it again."""
    from idp_common import api_adapter

    payload = [_compared_run("r1", 200)]
    # As DynamoDB returns cached metrics: integral and fractional Decimals.
    payload[0]["fieldMetrics"]["Class.Field0"] = {
        "accuracy": Decimal("0.5"),
        "tp": Decimal("3"),
    }
    reply = api_adapter._http_response(200, payload)
    body_in_reply = len(json.dumps(reply)) - len(json.dumps(dict(reply, body="")))

    # ``body=""`` still costs its two quote characters.
    assert index._wire_size(payload) == body_in_reply + 2


@pytest.mark.unit
def test_a_comparison_reads_each_configuration_once():
    runs = [_compared_run("r1", 5, 10), _compared_run("r2", 5, 10)]
    by_id = {run["testRunId"]: run for run in runs}
    with (
        patch.object(
            index, "get_test_results", side_effect=lambda rid, **_: by_id[rid]
        ),
        patch.object(index, "_get_test_run_config") as fetch,
        patch.object(index, "_load_sample_attribute_methods", return_value={}),
    ):
        index.compare_test_runs(["r1", "r2"])

    fetch.assert_not_called()


@pytest.mark.unit
def test_a_reply_that_certainly_fits_is_not_serialised_twice():
    """Escaping at most doubles a serialisation, so a compact size under half the
    budget needs no full measurement on the common ``getTestRun`` path."""
    with patch.object(index, "_wire_size", side_effect=AssertionError("measured")):
        size = index._fit_comparison_to_budget(
            [_compared_run("r1", 10)], 1_000_000, keep_config=True
        )

    assert size == index._compact_size([_compared_run("r1", 10)])


@pytest.mark.unit
def test_four_full_extractbench_pro_runs_fit_one_comparison_reply():
    runs = [_full_extractbench_pro_run(f"r{i}") for i in range(4)]

    out = _compare(runs)

    metrics = [v for k, v in out["metrics"].items() if not k.startswith("_")]
    assert index._wire_size(metrics) <= index._COMPARE_METRICS_BUDGET_BYTES
    for m in metrics:
        dropped = [k for k in index._COMPARE_SHEDDABLE_KEYS if not m.get(k)]
        assert m.get("omittedDetail", []) == [
            k for k in index._CACHE_DETAIL_KEYS if k in dropped
        ]


@pytest.mark.unit
def test_fitting_a_comparison_does_not_measure_the_whole_reply_after_every_drop():
    """Each full measurement of a multi-megabyte reply is spent inside the
    dispatcher's time budget."""
    runs = [_full_extractbench_pro_run(f"r{i}") for i in range(4)]
    for run in runs:
        run.pop("config")
    whole = []
    real = index._wire_size

    def counting(value):
        if value is runs:
            whole.append(1)
        return real(value)

    with patch.object(index, "_wire_size", side_effect=counting):
        index._fit_comparison_to_budget(runs, index._COMPARE_METRICS_BUDGET_BYTES)

    assert len(whole) <= 3


@pytest.mark.unit
def test_an_assembled_comparison_over_the_budget_says_so_in_the_log(caplog):
    runs = [_compared_run("r1", 5), _compared_run("r2", 5)]
    with patch.object(index, "_TEST_RUN_RESPONSE_BUDGET_BYTES", 10):
        _compare(runs)

    assert any("the assembled reply is" in r.getMessage() for r in caplog.records)
