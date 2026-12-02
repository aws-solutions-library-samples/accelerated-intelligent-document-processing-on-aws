# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for test_execution_aggregation_function Lambda.
"""

import json
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

# Add the function path to sys.path
FUNCTION_PATH = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "../../../../patterns/unified/src/test_execution_aggregation_function",
    )
)


def import_test_module():
    """Import the test_execution_aggregation index module."""
    if FUNCTION_PATH not in sys.path:
        sys.path.insert(0, FUNCTION_PATH)

    # Remove any cached index module
    if "index" in sys.modules:
        del sys.modules["index"]

    import index

    return index


@pytest.fixture
def mock_env():
    """Mock environment variables."""
    with patch.dict(
        os.environ,
        {
            "TRACKING_TABLE": "test-tracking-table",
            "LOG_LEVEL": "INFO",
            "OUTPUT_BUCKET": "test-output-bucket",
        },
    ):
        yield


@pytest.fixture
def lambda_context():
    """Mock Lambda context."""
    context = MagicMock()
    context.function_name = "test-function"
    context.invoked_function_arn = (
        "arn:aws:lambda:us-west-2:123456789012:function:test-function"
    )
    return context


def _record_run_files(table, run_id):
    """Give a mocked tracking table the run record listing every scanned document.

    The aggregation scores only the documents the run's own ``testrun#<id>`` record
    lists, so a fixture whose scan returns documents must list them there too.
    """
    keys = [item["ObjectKey"] for item in table.scan.return_value["Items"]]
    table.get_item.return_value = {
        "Item": {"Files": [key.removeprefix(f"{run_id}/") for key in keys]}
    }
    return table


@pytest.fixture
def mock_dynamodb_table():
    """Mock DynamoDB table."""
    table = MagicMock()
    table.scan.return_value = {
        "Items": [
            {
                "PK": "doc#test-run-123#doc1.pdf",
                "ObjectKey": "test-run-123/doc1.pdf",
                "EvaluationStatus": "COMPLETED",
                "EvaluationReportUri": "s3://bucket/doc1.pdf/evaluation/report.md",
            },
            {
                "PK": "doc#test-run-123#doc2.pdf",
                "ObjectKey": "test-run-123/doc2.pdf",
                "EvaluationStatus": "COMPLETED",
                "EvaluationReportUri": "s3://bucket/doc2.pdf/evaluation/report.md",
            },
        ]
    }
    return table


@pytest.fixture
def mock_s3_results():
    """Mock S3 evaluation results."""
    return {
        "overall_metrics": {"weighted_overall_score": 0.95},
        "section_results": [
            {
                "section_id": "1",
                "stickler_comparison_result": {
                    "tp": 10,
                    "fp": 1,
                    "tn": 5,
                    "fn": 2,
                },
            }
        ],
    }


@pytest.mark.unit
class TestHandler:
    """Tests for Lambda handler function."""

    def test_handler_success(self, mock_env, lambda_context):
        """Test successful handler execution."""
        index = import_test_module()

        event = {"test_run_id": "test-run-123"}

        with patch.object(index, "aggregate_test_run_with_stickler") as mock_aggregate:
            mock_aggregate.return_value = {
                "overall_accuracy": 0.85,
                "document_count": 2,
            }

            response = index.handler(event, lambda_context)

            assert response["statusCode"] == 200
            body = json.loads(response["body"])
            assert body["overall_accuracy"] == 0.85
            assert body["document_count"] == 2
            mock_aggregate.assert_called_once_with(
                "test-run-123", "test-tracking-table"
            )

    def test_handler_missing_test_run_id(self, mock_env, lambda_context):
        """Test handler with missing test_run_id."""
        index = import_test_module()

        event = {}

        response = index.handler(event, lambda_context)

        assert response["statusCode"] == 500
        body = json.loads(response["body"])
        assert "error" in body
        assert "test_run_id" in body["error"]

    def test_handler_aggregation_error(self, mock_env, lambda_context):
        """Test handler when aggregation fails."""
        index = import_test_module()

        event = {"test_run_id": "test-run-123"}

        with patch.object(index, "aggregate_test_run_with_stickler") as mock_aggregate:
            mock_aggregate.side_effect = Exception("DynamoDB error")

            response = index.handler(event, lambda_context)

            assert response["statusCode"] == 500
            body = json.loads(response["body"])
            assert "error" in body
            assert "DynamoDB error" in body["error"]


@pytest.mark.unit
class TestAggregation:
    """Tests for aggregation logic."""

    def test_load_comparison_results(
        self, mock_env, mock_dynamodb_table, mock_s3_results
    ):
        """Test loading comparison results from DynamoDB and S3."""
        index = import_test_module()

        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = _record_run_files(
                mock_dynamodb_table, "test-run-123"
            )
            with patch.object(index, "_load_s3_json") as mock_load_s3:
                mock_load_s3.return_value = mock_s3_results

                results, scores, graded, excluded, _cls = (
                    index._load_comparison_results("test-run-123", "test-table")
                )

                assert len(results) == 2  # Two documents with stickler results
                assert len(scores) == 2  # Two weighted scores
                assert "test-run-123/doc1.pdf" in scores
                assert "test-run-123/doc2.pdf" in scores
                assert scores["test-run-123/doc1.pdf"] == 0.95
                # No doc_split_metrics in this fixture → empty graded map.
                assert graded == {}
                # No no-op sections in this fixture → empty excluded list.
                assert excluded == []

    def test_load_comparison_results_skips_incomplete(self, mock_env):
        """Test that incomplete evaluations are skipped."""
        index = import_test_module()

        incomplete_table = MagicMock()
        incomplete_table.scan.return_value = {
            "Items": [
                {
                    "PK": "doc#test-run-123#doc1.pdf",
                    "ObjectKey": "test-run-123/doc1.pdf",
                    "EvaluationStatus": "RUNNING",  # Not completed
                    "EvaluationReportUri": "s3://bucket/doc1.pdf/evaluation/report.md",
                }
            ]
        }

        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = _record_run_files(
                incomplete_table, "test-run-123"
            )

            results, scores, graded, excluded, _cls = index._load_comparison_results(
                "test-run-123", "test-table"
            )

            assert len(results) == 0
            assert len(scores) == 0
            assert graded == {}
            assert excluded == []

    def test_empty_metrics(self, mock_env):
        """Test empty metrics structure."""
        index = import_test_module()

        metrics = index._empty_metrics()

        assert metrics["overall_accuracy"] is None
        assert metrics["weighted_overall_scores"] == {}
        assert metrics["avg_weighted_overall_score"] is None
        assert metrics["average_confidence"] is None
        assert metrics["document_count"] == 0
        assert "accuracy_breakdown" in metrics
        # graded_packet_metrics is always present in the empty shape so the
        # resolver's DynamoDB write never misses the key (the stale-cache
        # guard in test_results_resolver keys on its presence).
        assert metrics["graded_packet_metrics"] == {}
        # excluded_documents / excluded_document_count follow the same idiom
        # so the UI never has to distinguish "field absent" from "0 excluded".
        assert metrics["excluded_documents"] == []
        assert metrics["excluded_document_count"] == 0

    def test_average_weighted_overall_score(self, mock_env):
        """Run-level roll-up of the per-document weighted scores.

        An unweighted mean ACROSS documents, so it matches the figure the Test
        Studio UI has always shown as "Avg Weighted Score". Documents with no
        score (``None``) are skipped rather than counted as zero — otherwise a
        single unscored document would silently drag the run-level number down.
        """
        index = import_test_module()

        assert index.average_weighted_overall_score(
            {"doc1.pdf": 0.9, "doc2.pdf": 0.7}
        ) == pytest.approx(0.8)

        # None scores are excluded from both numerator and denominator.
        assert index.average_weighted_overall_score(
            {"doc1.pdf": 0.9, "doc2.pdf": 0.7, "doc3.pdf": None}
        ) == pytest.approx(0.8)

        # So are non-finite ones — a single NaN would otherwise make the whole
        # run-level mean NaN. Matches the UI's parseWeightedOverallScoresFinite.
        assert index.average_weighted_overall_score(
            {"doc1.pdf": 0.9, "doc2.pdf": 0.7, "doc3.pdf": float("nan")}
        ) == pytest.approx(0.8)
        assert index.average_weighted_overall_score(
            {"doc1.pdf": 0.9, "doc2.pdf": 0.7, "doc3.pdf": float("-inf")}
        ) == pytest.approx(0.8)
        assert index.average_weighted_overall_score({"doc1.pdf": float("nan")}) is None

        # No usable scores → None, never 0.0 (which would read as "perfectly bad").
        assert index.average_weighted_overall_score({}) is None
        assert index.average_weighted_overall_score(None) is None
        assert index.average_weighted_overall_score({"doc1.pdf": None}) is None

    def test_calculate_false_alarm_rate(self, mock_env):
        """Test false alarm rate calculation.

        FAR = FA / (FA + TN), using Stickler's false-alarm count rather than the
        combined ``fp``. Since ``fp == fa + fd``, using ``fp`` here would fold
        false discoveries into the false-alarm rate.
        """
        index = import_test_module()

        # FA / (FA + TN) — fd present and must NOT contribute.
        metrics = {"fa": 2, "fd": 5, "fp": 7, "tn": 8}
        rate = index._calculate_false_alarm_rate(metrics)
        assert rate == 0.2  # 2 / (2 + 8), not 7 / (7 + 8)

        # Zero denominator → None so external Athena / BI queries can
        # distinguish "unmeasurable" (no fa+tn signal) from "measured
        # zero" via IS NULL (finding from #625 review — flipping to
        # 0.0 broke that SQL predicate).
        metrics = {"fa": 0, "tn": 0}
        rate = index._calculate_false_alarm_rate(metrics)
        assert rate is None

    def test_calculate_false_discovery_rate(self, mock_env):
        """Test false discovery rate calculation.

        FDR = FD / (FD + TP), using Stickler's false-discovery count rather than
        the combined ``fp`` (see ``test_calculate_false_alarm_rate``).
        """
        index = import_test_module()

        # FD / (FD + TP) — fa present and must NOT contribute.
        metrics = {"fd": 3, "fa": 4, "fp": 7, "tp": 7}
        rate = index._calculate_false_discovery_rate(metrics)
        assert rate == 0.3  # 3 / (3 + 7), not 7 / (7 + 7)

        # Zero denominator → None (see test_calculate_false_alarm_rate
        # for the Athena IS NULL rationale).
        metrics = {"fd": 0, "tp": 0}
        rate = index._calculate_false_discovery_rate(metrics)
        assert rate is None

    def test_far_fdr_match_per_doc_evaluation_service_formulas(self, mock_env):
        """Run-level FAR/FDR must equal the per-doc formulas on the same counts.

        The per-doc path
        (``idp_common.evaluation.stickler_backend.results.transform_stickler_result``)
        derives FAR from ``fa``/``tn`` and FDR from ``fd``/``tp``. This Lambda
        previously used the combined ``fp`` for both, so the per-document detail
        view and the run-level dashboard reported different error rates for the
        same document whenever both ``fa`` and ``fd`` were non-zero. Pin the
        agreement so the two paths can't drift apart again.
        """
        index = import_test_module()

        # Counts with BOTH error classes present — the case where fp-based and
        # fa/fd-based formulas diverge. Respects Stickler's fp == fa + fd.
        counts = {"tp": 5, "fa": 2, "fd": 3, "fp": 5, "tn": 4, "fn": 1}

        # Per-doc formulas, transcribed from stickler_backend/results.py.
        expected_far = counts["fa"] / (counts["fa"] + counts["tn"])
        expected_fdr = counts["fd"] / (counts["fd"] + counts["tp"])

        assert index._calculate_false_alarm_rate(counts) == pytest.approx(expected_far)
        assert index._calculate_false_discovery_rate(counts) == pytest.approx(
            expected_fdr
        )

        # And confirm the old fp-based formulas really would have disagreed,
        # so this test fails loudly if someone reverts to them.
        assert expected_far != pytest.approx(
            counts["fp"] / (counts["fp"] + counts["tn"])
        )
        assert expected_fdr != pytest.approx(
            counts["fp"] / (counts["fp"] + counts["tp"])
        )

    def test_aggregate_graded_packet_metrics_empty(self, mock_env):
        """Empty per-doc map → empty bundle so the UI can skip the panel."""
        index = import_test_module()
        assert index._aggregate_graded_packet_metrics({}) == {}

    def test_aggregate_graded_packet_metrics_all_present(self, mock_env):
        """Simple unweighted mean across documents, matching weighted_overall_scores."""
        index = import_test_module()
        per_doc = {
            "doc1.pdf": {
                "final_score": 0.9,
                "clustering_score": 1.0,
                "v_measure": 1.0,
                "rand_index": 1.0,
                "avg_ordering_score": 0.8,
            },
            "doc2.pdf": {
                "final_score": 0.7,
                "clustering_score": 0.8,
                "v_measure": 0.6,
                "rand_index": 0.9,
                "avg_ordering_score": 0.5,
            },
        }
        result = index._aggregate_graded_packet_metrics(per_doc)
        assert result["document_count"] == 2
        assert result["per_document"] == per_doc
        assert result["mean"]["final_score"] == pytest.approx(0.8)
        assert result["mean"]["clustering_score"] == pytest.approx(0.9)
        assert result["mean"]["v_measure"] == pytest.approx(0.8)
        assert result["mean"]["rand_index"] == pytest.approx(0.95)
        assert result["mean"]["avg_ordering_score"] == pytest.approx(0.65)

    def test_aggregate_graded_packet_metrics_partial_coverage(self, mock_env):
        """Docs missing a given key are excluded from that key's mean, not
        treated as zero. Otherwise older payloads (pre-R14, missing all fields)
        would drag the mean down for the newer docs in the same run."""
        index = import_test_module()
        per_doc = {
            "doc_new.pdf": {"final_score": 0.9, "v_measure": 0.85},
            # Missing v_measure — must not zero-fill.
            "doc_partial.pdf": {"final_score": 0.7},
            # Entirely absent (old payload). Present as a key with an empty
            # dict because _load_comparison_results filters non-numeric values.
            "doc_old.pdf": {},
        }
        result = index._aggregate_graded_packet_metrics(per_doc)
        # per_document is the full map — the UI decides what to render per doc.
        assert result["document_count"] == 3
        # Means average over docs that actually reported the key.
        assert result["mean"]["final_score"] == pytest.approx(0.8)  # (0.9 + 0.7) / 2
        assert result["mean"]["v_measure"] == pytest.approx(0.85)  # (0.85) / 1
        # Keys no doc reported are omitted rather than emitting null.
        assert "clustering_score" not in result["mean"]
        assert "rand_index" not in result["mean"]
        assert "avg_ordering_score" not in result["mean"]

    def test_load_comparison_results_flags_docs_with_null_weighted_score(
        self, mock_env
    ):
        """Docs whose sections are all no-ops emit ``weighted_overall_score: None``.

        The aggregator must (a) exclude those docs from ``doc_weighted_scores``
        so the UI histogram + lowest-scores tables don't render a synthetic
        0.0 bar, and (b) still surface them via ``excluded_doc_keys`` so a
        follow-up UI change can render an "N excluded" tile.
        """
        index = import_test_module()

        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {
                    "PK": "doc#test-run-123#scored.pdf",
                    "ObjectKey": "test-run-123/scored.pdf",
                    "EvaluationStatus": "COMPLETED",
                },
                {
                    "PK": "doc#test-run-123#noop.pdf",
                    "ObjectKey": "test-run-123/noop.pdf",
                    "EvaluationStatus": "COMPLETED",
                },
            ]
        }

        def fake_load(uri):
            if "scored.pdf" in uri:
                return {
                    "overall_metrics": {"weighted_overall_score": 0.9},
                    "section_results": [
                        {"section_id": "1", "stickler_comparison_result": {"tp": 1}}
                    ],
                }
            return {
                "overall_metrics": {
                    "weighted_overall_score": None,
                    "evaluation_excluded": True,
                    "exclusion_reason": "no_extractable_schema",
                },
                "section_results": [
                    {
                        "section_id": "1",
                        # Excluded sections carry no stickler_comparison_result;
                        # the metrics dict flags them evaluation_skipped.
                        "metrics": {
                            "evaluation_skipped": True,
                            "weighted_overall_score": None,
                        },
                    }
                ],
            }

        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = _record_run_files(table, "test-run-123")
            with patch.object(index, "_load_s3_json", side_effect=fake_load):
                results, scores, _graded, excluded, _cls = (
                    index._load_comparison_results("test-run-123", "test-table")
                )

        # Only the scored doc contributed a Stickler comparison result and a
        # weighted score. The no-op doc is absent from ``doc_weighted_scores``
        # and present in ``excluded_doc_keys``.
        assert len(results) == 1
        assert set(scores) == {"test-run-123/scored.pdf"}
        assert scores["test-run-123/scored.pdf"] == 0.9
        assert excluded == ["test-run-123/noop.pdf"]

    def test_load_comparison_results_reads_graded_packet_metrics(self, mock_env):
        """When ``doc_split_metrics`` is present in results.json, the graded
        packet fields flow into ``doc_graded_packet_scores`` keyed by doc.
        Non-numeric / null values are filtered so a partial payload doesn't
        crash aggregation downstream.
        """
        index = import_test_module()

        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {
                    "PK": "doc#test-run-123#doc1.pdf",
                    "ObjectKey": "test-run-123/doc1.pdf",
                    "EvaluationStatus": "COMPLETED",
                },
            ]
        }
        payload = {
            "overall_metrics": {"weighted_overall_score": 0.9},
            "section_results": [
                {"section_id": "1", "stickler_comparison_result": {"tp": 1}}
            ],
            "doc_split_metrics": {
                # Numeric — forwarded.
                "final_score": 0.85,
                "v_measure": 0.9,
                # Non-numeric — dropped (defensive, in case older Python code
                # ever emits a serialized None for these).
                "clustering_score": None,
                "rand_index": "bad",
                "avg_ordering_score": 0.75,
                # Extraneous field — ignored (whitelist by _GRADED_PACKET_KEYS).
                "page_level_accuracy": 0.99,
            },
        }
        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = _record_run_files(table, "test-run-123")
            with patch.object(index, "_load_s3_json", return_value=payload):
                _, _, graded, _excluded, _cls = index._load_comparison_results(
                    "test-run-123", "test-table"
                )

        assert set(graded) == {"test-run-123/doc1.pdf"}
        # Only the three numeric graded fields make it in; the non-numeric
        # ones are filtered and page_level_accuracy is not a graded field.
        assert graded["test-run-123/doc1.pdf"] == {
            "final_score": 0.85,
            "v_measure": 0.9,
            "avg_ordering_score": 0.75,
        }

    def test_load_comparison_results_reads_classification_errors(self, mock_env):
        """The per-section class detail must reach the run level.

        It was computed for every document and then discarded here, which is why
        a misclassified document was invisible in Test Studio except as a dip in
        an aggregate percentage.
        """
        index = import_test_module()

        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {
                    "PK": "doc#test-run-123#doc1.pdf",
                    "ObjectKey": "test-run-123/doc1.pdf",
                    "EvaluationStatus": "COMPLETED",
                },
            ]
        }
        payload = {
            "overall_metrics": {"weighted_overall_score": 0.9},
            "section_results": [
                {"section_id": "1", "stickler_comparison_result": {"tp": 1}}
            ],
            "doc_split_metrics": {
                "section_details_with_order": [
                    {
                        "section_id": "section_1",
                        "ground_truth_class": "Invoice",
                        "ground_truth_pages": [0, 1],
                        "predicted_class": "Receipt",
                        "predicted_pages": [0, 1],
                        "order_matched": False,
                    },
                    {
                        "section_id": "section_2",
                        "ground_truth_class": "W2",
                        "ground_truth_pages": [2],
                        "predicted_class": "W2",
                        "predicted_pages": [2],
                        "order_matched": True,
                    },
                ]
            },
        }
        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = _record_run_files(table, "test-run-123")
            with patch.object(index, "_load_s3_json", return_value=payload):
                _, _, _graded, _excluded, cls_errors = index._load_comparison_results(
                    "test-run-123", "test-table"
                )

        # Only the mismatched section is reported; the agreeing one is not noise.
        assert set(cls_errors) == {"test-run-123/doc1.pdf"}
        assert len(cls_errors["test-run-123/doc1.pdf"]) == 1
        error = cls_errors["test-run-123/doc1.pdf"][0]
        assert error["kind"] == "class"
        assert error["expected_class"] == "Invoice"
        assert error["predicted_class"] == "Receipt"
        assert error["section_id"] == "section_1"

    def test_classification_error_kinds_are_distinguished(self, mock_env):
        """A wrong class, a missing section and a wrong page order differ.

        Conflating them would misdirect whoever is debugging: only ``class``
        means extraction ran the wrong schema. Nor is the matcher's "No Match" a
        class: a section it paired with nothing is ``unmatched``, and so is one
        it reports as unmatched under any predicted class. With nothing in the
        record to say a predicted section is missing from it, an empty overlap
        is reported as one, unmarked.
        """
        index = import_test_module()

        errors = index._classification_errors_for_doc(
            "d.pdf",
            {
                "section_details_with_order": [
                    {
                        "section_id": "s1",
                        "ground_truth_class": "Invoice",
                        "predicted_class": "Receipt",
                    },
                    {
                        "section_id": "s2",
                        "ground_truth_class": "Invoice",
                        "predicted_class": None,
                    },
                    {
                        "section_id": "s3",
                        "ground_truth_class": "Invoice",
                        "predicted_class": "Invoice",
                        "order_matched": False,
                    },
                    {
                        "section_id": "s4",
                        "ground_truth_class": "Invoice",
                        "predicted_class": "Invoice",
                        "order_matched": True,
                    },
                    {
                        "section_id": "s5",
                        "ground_truth_class": "Invoice",
                        "ground_truth_pages": [5, 6],
                        "matched": False,
                        "order_matched": False,
                        "matched_section_id": None,
                        "predicted_class": "No Match",
                        "predicted_pages": [],
                    },
                    {
                        "section_id": "s6",
                        "ground_truth_class": "Invoice",
                        "matched": False,
                        "matched_section_id": None,
                        "predicted_class": "Invoice",
                    },
                ]
            },
        )

        assert [e["kind"] for e in errors] == [
            "class",
            "unmatched",
            "order",
            "unmatched",
            "unmatched",
        ]
        no_match = errors[3]
        assert no_match["predicted_class"] is None
        assert no_match["predicted_sections"] == []
        assert no_match["predicted_section_count"] == 0
        assert "predicted_sections_incomplete" not in no_match

    def test_classification_errors_tolerate_a_malformed_payload(self, mock_env):
        """A missing or non-list section detail must not fail the whole run."""
        index = import_test_module()

        assert index._classification_errors_for_doc("d.pdf", {}) == []
        assert (
            index._classification_errors_for_doc(
                "d.pdf", {"section_details_with_order": None}
            )
            == []
        )
        assert (
            index._classification_errors_for_doc(
                "d.pdf", {"section_details_with_order": ["not-a-dict", 5]}
            )
            == []
        )

    def test_collect_classification_errors_caps_and_reports_the_total(self, mock_env):
        """The run result is one DynamoDB attribute, so the list must be bounded.

        And the cap must not hide the scale of the problem: ``total`` is the
        uncapped count, and class errors sort ahead of page-order nits so a noisy
        run cannot push the ones that matter past the cap.
        """
        index = import_test_module()

        per_doc = {
            f"order{i}.pdf": [
                {
                    "doc_key": f"order{i}.pdf",
                    "kind": "order",
                    "expected_class": "A",
                    "predicted_class": "A",
                }
            ]
            for i in range(index.MAX_CLASSIFICATION_ERRORS + 50)
        }
        per_doc["wrong.pdf"] = [
            {
                "doc_key": "wrong.pdf",
                "kind": "class",
                "expected_class": "A",
                "predicted_class": "B",
            }
        ]

        result = index._collect_classification_errors(per_doc)

        assert len(result["errors"]) == index.MAX_CLASSIFICATION_ERRORS
        assert result["total"] == index.MAX_CLASSIFICATION_ERRORS + 51
        assert result["truncated"] is True
        assert result["documents_affected"] == index.MAX_CLASSIFICATION_ERRORS + 51
        # The class error survived the cap despite being added last.
        assert result["errors"][0]["kind"] == "class"
        assert result["errors"][0]["doc_key"] == "wrong.pdf"

    def test_collect_classification_errors_on_a_clean_run(self, mock_env):
        """A run with nothing wrong reports zero, not absence."""
        index = import_test_module()

        result = index._collect_classification_errors({})

        assert result == {
            "errors": [],
            "total": 0,
            "documents_affected": 0,
            "truncated": False,
        }

    def test_load_s3_json(self, mock_env):
        """Test loading JSON from S3."""
        index = import_test_module()

        mock_response = {"Body": MagicMock()}
        mock_response["Body"].read.return_value = b'{"key": "value"}'

        with patch.object(index, "s3_client") as mock_s3:
            mock_s3.get_object.return_value = mock_response

            result = index._load_s3_json("s3://test-bucket/test-key.json")

            assert result == {"key": "value"}
            mock_s3.get_object.assert_called_once_with(
                Bucket="test-bucket", Key="test-key.json"
            )

    def test_load_s3_json_invalid_uri(self, mock_env):
        """Test loading JSON with invalid S3 URI."""
        index = import_test_module()

        with pytest.raises(ValueError, match="Invalid S3 URI"):
            index._load_s3_json("http://example.com/file.json")

    def test_stickler_bulk_confidence_aggregation(self, mock_env):
        """
        Test that Stickler bulk aggregator correctly processes prediction_confidences.

        This validates the complete flow:
        1. Multiple documents with prediction_confidences in comparison results
        2. Stickler's aggregate_from_comparisons() processes them
        3. process_eval.confidence_metrics contains pattern-based aggregated metrics
        """
        # Create comparison results matching our S3 format (with prediction_confidences from Rich Value Pattern)
        comparison_results = [
            # Document 1
            {
                "field_comparisons": [
                    {
                        "field_path": "Agency",
                        "expected_key": "Agency",
                        "actual_key": "Agency",
                        "match": True,
                        "score": 1.0,
                    },
                    {
                        "field_path": "LineItems[0].Rate",
                        "expected_key": "LineItems[0].Rate",
                        "actual_key": "LineItems[0].Rate",
                        "match": True,
                        "score": 1.0,
                    },
                    {
                        "field_path": "LineItems[1].Rate",
                        "expected_key": "LineItems[1].Rate",
                        "actual_key": "LineItems[1].Rate",
                        "match": False,
                        "score": 0.8,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.99,
                    "LineItems[0].Rate": 0.95,
                    "LineItems[1].Rate": 0.92,
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.85,
            },
            # Document 2
            {
                "field_comparisons": [
                    {
                        "field_path": "Agency",
                        "expected_key": "Agency",
                        "actual_key": "Agency",
                        "match": True,
                        "score": 1.0,
                    },
                    {
                        "field_path": "LineItems[0].Rate",
                        "expected_key": "LineItems[0].Rate",
                        "actual_key": "LineItems[0].Rate",
                        "match": False,
                        "score": 0.7,
                    },
                    {
                        "field_path": "LineItems[1].Rate",
                        "expected_key": "LineItems[1].Rate",
                        "actual_key": "LineItems[1].Rate",
                        "match": True,
                        "score": 1.0,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.97,
                    "LineItems[0].Rate": 0.88,
                    "LineItems[1].Rate": 0.94,
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.82,
            },
        ]

        # Import Stickler and test aggregation
        from stickler.structured_object_evaluator.bulk_structured_model_evaluator import (
            aggregate_from_comparisons,
        )

        process_eval = aggregate_from_comparisons(comparison_results)

        # Validate that confidence_metrics exists
        assert process_eval.confidence_metrics is not None, (
            "Stickler should return confidence_metrics"
        )

        # Validate structure
        confidence_metrics = process_eval.confidence_metrics
        assert "overall" in confidence_metrics
        assert "fields" in confidence_metrics
        assert "coverage" in confidence_metrics

        # Validate what Stickler actually returns
        fields = confidence_metrics.get("fields", {})

        # Stickler returns PATH-BASED keys (with array indices), not pattern-based
        # This is expected behavior - Stickler doesn't do pattern aggregation
        assert "Agency" in fields, "Should have Agency field"
        assert "LineItems[0].Rate" in fields, (
            "Should have LineItems[0].Rate (path-based)"
        )
        assert "LineItems[1].Rate" in fields, (
            "Should have LineItems[1].Rate (path-based)"
        )

        # Validate metrics structure (Stickler's default metrics may vary)
        agency_metrics = fields["Agency"]
        assert "auroc" in agency_metrics, "Should have AUROC metric"
        # Note: ECE/Brier may not be present unless explicitly configured

        # Validate LineItems metrics
        line_item_0_metrics = fields["LineItems[0].Rate"]
        assert "auroc" in line_item_0_metrics, "Should have AUROC metric"

        # Validate coverage tracking
        coverage = confidence_metrics.get("coverage", {})
        assert coverage.get("fields_with_confidence", 0) > 0, (
            "Should track fields with confidence"
        )
        assert coverage.get("fields_total", 0) > 0, "Should track total fields"

        # Check overall metrics exist
        overall = confidence_metrics.get("overall", {})
        assert overall is not None, "Should have overall metrics"

        # Check what field_metrics contains (for accuracy)
        field_metrics = process_eval.field_metrics
        if field_metrics:
            field_metrics_keys = list(field_metrics.keys())
            print("\n=== ACCURACY field_metrics ===")
            print(f"   - Keys: {field_metrics_keys[:5]}")
        else:
            print("\n=== ACCURACY field_metrics ===")
            print("   - ❌ Empty (may need schema/configuration)")

        print("\n=== CONFIDENCE confidence_metrics ===")
        print(f"   - Fields (path-based): {list(fields.keys())}")
        print(
            f"   - Coverage: {coverage.get('fields_with_confidence')}/{coverage.get('fields_total')}"
        )
        print(f"   - Overall AUROC: {overall.get('auroc', {}).get('value')}")

        # Compare key formats
        if field_metrics:
            fm_sample = (
                list(field_metrics.keys())[1]
                if len(field_metrics) > 1
                else list(field_metrics.keys())[0]
            )
            cm_sample = (
                list(fields.keys())[1] if len(fields) > 1 else list(fields.keys())[0]
            )
            print("\n=== KEY FORMAT ===")
            print(f"   field_metrics:      {fm_sample}")
            print(f"   confidence_metrics: {cm_sample}")
            print(f"   Same format: {fm_sample == cm_sample}")
        else:
            print("\n⚠️  NOTE: field_metrics is empty, can't compare formats")
            print(
                "   UI expects confidence_metrics.fields keys to match field_metrics keys"
            )
            print("   Both should use the SAME format (path-based or pattern-based)")

        print(
            f"\n✅ Test passed: Stickler returns confidence_metrics with {len(fields)} fields"
        )

    def test_pattern_aggregation_enhancement(self, mock_env):
        """
        Test that pattern aggregation collapses list-indexed confidence paths
        into pattern keys and computes standard Stickler calibration metrics
        on the pooled sample.

        R7 replaced the old sklearn-based ``_enhance_confidence_metrics_with_patterns``
        post-pass with ``_IndexCollapsingConfidenceAccumulator``. This test
        drives the new accumulator directly (which is what the aggregation
        Lambda's ``BulkStructuredModelEvaluator`` does internally).

        This validates:
        1. Path-based keys (``LineItems[0].Rate``, ``LineItems[1].Rate``) get
           aggregated to the pattern key (``LineItems.Rate``).
        2. AUROC / Brier / ECE are computed on the pooled per-pattern sample.
        3. Sample counts are correct (all indices across all docs land in one
           bucket).
        """
        index = import_test_module()
        from stickler.structured_object_evaluator.models.confidence import (
            AUROCMetric,
            BrierScoreMetric,
            ECEMetric,
        )

        # Create comparison results with nested array fields
        comparison_results = [
            # Document 1: 2 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": True,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": False,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.99,
                    "LineItems[0].Rate": 0.95,  # Match=True (high confidence, correct)
                    "LineItems[1].Rate": 0.92,  # Match=False (high confidence, wrong)
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.85,
            },
            # Document 2: 3 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": False,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": True,
                    },
                    {
                        "field_path": "LineItems[2]",
                        "expected_key": "LineItems[2]",
                        "match": True,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.97,
                    "LineItems[0].Rate": 0.88,  # Match=False (lower confidence, wrong)
                    "LineItems[1].Rate": 0.94,  # Match=True (high confidence, correct)
                    "LineItems[2].Rate": 0.91,  # Match=True (high confidence, correct)
                },
                "confusion_matrix": {"tp": 3, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.82,
            },
            # Document 3: 1 line item
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": True,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.98,
                    "LineItems[0].Rate": 0.97,  # Match=True (high confidence, correct)
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 0},
                "overall_score": 0.95,
            },
            # Document 4: 2 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": True,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": False,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.96,
                    "LineItems[0].Rate": 0.89,
                    "LineItems[1].Rate": 0.65,  # Match=False (low confidence, wrong)
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.75,
            },
            # Document 5: 2 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": True,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": True,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.99,
                    "LineItems[0].Rate": 0.93,
                    "LineItems[1].Rate": 0.90,
                },
                "confusion_matrix": {"tp": 3, "fp": 0, "tn": 0, "fn": 0},
                "overall_score": 0.92,
            },
            # Document 6: 3 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": False,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": True,
                    },
                    {
                        "field_path": "LineItems[2]",
                        "expected_key": "LineItems[2]",
                        "match": True,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.95,
                    "LineItems[0].Rate": 0.72,  # Match=False (medium confidence, wrong)
                    "LineItems[1].Rate": 0.96,
                    "LineItems[2].Rate": 0.88,
                },
                "confusion_matrix": {"tp": 3, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.80,
            },
            # Document 7: 2 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": True,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": False,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.97,
                    "LineItems[0].Rate": 0.94,
                    "LineItems[1].Rate": 0.68,  # Match=False (low confidence, wrong)
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.78,
            },
            # Document 8: 1 line item
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": True,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.98,
                    "LineItems[0].Rate": 0.91,
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 0},
                "overall_score": 0.93,
            },
            # Document 9: 2 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": True,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": True,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.96,
                    "LineItems[0].Rate": 0.87,
                    "LineItems[1].Rate": 0.92,
                },
                "confusion_matrix": {"tp": 3, "fp": 0, "tn": 0, "fn": 0},
                "overall_score": 0.89,
            },
            # Document 10: 2 line items
            {
                "field_comparisons": [
                    {"field_path": "Agency", "expected_key": "Agency", "match": True},
                    {
                        "field_path": "LineItems[0]",
                        "expected_key": "LineItems[0]",
                        "match": False,
                    },
                    {
                        "field_path": "LineItems[1]",
                        "expected_key": "LineItems[1]",
                        "match": True,
                    },
                ],
                "prediction_confidences": {
                    "Agency": 0.94,
                    "LineItems[0].Rate": 0.58,  # Match=False (very low confidence, wrong)
                    "LineItems[1].Rate": 0.95,
                },
                "confusion_matrix": {"tp": 2, "fp": 0, "tn": 0, "fn": 1},
                "overall_score": 0.73,
            },
        ]

        # Reshape the fixture so field_comparisons carry the leaf-level
        # ``actual_key`` that Stickler's extractor joins on (fixture originally
        # had entries at the LineItems[N] object level for the old sklearn
        # post-pass which walked its own match map).
        for cr in comparison_results:
            new_fcs = []
            for fc in cr["field_comparisons"]:
                key = fc.get("field_path") or fc.get("expected_key")
                if key == "Agency":
                    new_fcs.append(
                        {
                            **fc,
                            "actual_key": key,
                            "field_path": key,
                            "expected_key": key,
                            "score": 1.0 if fc["match"] else 0.0,
                        }
                    )
                elif key and key.startswith("LineItems["):
                    # Materialize as LineItems[N].Rate to match the confidence key.
                    leaf = f"{key}.Rate"
                    new_fcs.append(
                        {
                            **fc,
                            "actual_key": leaf,
                            "field_path": leaf,
                            "expected_key": leaf,
                            "score": 1.0 if fc["match"] else 0.0,
                        }
                    )
                else:
                    new_fcs.append(fc)
            cr["field_comparisons"] = new_fcs

        # Drive the new accumulator directly.
        acc = index._IndexCollapsingConfidenceAccumulator(
            metrics=[AUROCMetric(), ECEMetric(), BrierScoreMetric()]
        )
        for cr in comparison_results:
            acc.accumulate(cr, None)
        enhanced_confidence_metrics = acc.compute()

        assert enhanced_confidence_metrics is not None, (
            "Should return aggregated confidence metrics"
        )
        fields = enhanced_confidence_metrics.get("fields", {})

        # Pattern-based key present (indices collapsed to the pattern).
        assert "LineItems.Rate" in fields, (
            "Should have pattern-based key LineItems.Rate"
        )

        line_items_rate = fields["LineItems.Rate"]
        # Stickler emits AUROC / ECE / Brier under these keys.
        assert "auroc" in line_items_rate, "Should have AUROC"
        assert "brier_score" in line_items_rate, "Should have Brier score"
        assert "ece" in line_items_rate, "Should have ECE (with bins)"

        # AUROC / Brier in [0, 1] on a real sample.
        auroc = line_items_rate["auroc"]["value"]
        assert auroc is not None, "AUROC should be computed"
        assert 0 <= auroc <= 1, f"AUROC should be in [0,1], got {auroc}"
        brier = line_items_rate["brier_score"]["value"]
        assert brier is not None, "Brier score should be computed"
        assert 0 <= brier <= 1, f"Brier score should be in [0,1], got {brier}"

        # Sample count derives from ECE bins — 20 line items across 10 docs
        # (matches the fixture).
        total_from_bins = sum(b.get("count", 0) for b in line_items_rate["ece"]["bins"])
        assert total_from_bins == 20, (
            f"Should have 20 samples pooled across all LineItems indices, "
            f"got {total_from_bins}"
        )

        print("\n=== PATTERN AGGREGATION RESULTS ===")
        print("   LineItems.Rate:")
        print(f"     - AUROC: {auroc}")
        print(f"     - Brier: {brier}")
        print(f"     - Sample count: {total_from_bins}")
        print("\n✅ Pattern aggregation successfully enhanced confidence metrics")

        # ECARB computation test removed - Stickler v0.4.0 has specific requirements
        # for ECARB that are not satisfied by this test's mock data structure.
        # ECARB validation is covered by integration tests with real data.


@pytest.mark.unit
class TestBrierScoreKeyRename:
    """Regression: Stickler's BrierScoreMetric emits under ``brier_score`` but
    the Test Studio UI (TestResults.tsx, TestComparison.tsx) + awsjson-types
    still read ``brier`` (matching the deleted sklearn post-pass's key).
    ``_rename_brier_score_key`` maps the accumulator output to the UI-expected
    key at the aggregation boundary.
    """

    def test_renames_overall_brier_score_to_brier(self, mock_env):
        index = import_test_module()
        cm = {
            "overall": {
                "auroc": {"value": 0.9},
                "brier_score": {"value": 0.2},
                "ece": {"value": 0.05},
            },
        }
        out = index._rename_brier_score_key(cm)
        assert "brier" in out["overall"]
        assert out["overall"]["brier"] == {"value": 0.2}
        assert "brier_score" not in out["overall"]

    def test_renames_per_field_brier_score_to_brier(self, mock_env):
        index = import_test_module()
        cm = {
            "fields": {
                "LineItems.Rate": {
                    "auroc": {"value": 0.8},
                    "brier_score": {"value": 0.3},
                },
                "Agency": {
                    "auroc": {"value": 0.95},
                    "brier_score": {"value": 0.1},
                },
            },
        }
        out = index._rename_brier_score_key(cm)
        for field_name in ("LineItems.Rate", "Agency"):
            assert "brier" in out["fields"][field_name]
            assert "brier_score" not in out["fields"][field_name]

    def test_passthrough_on_none_or_empty(self, mock_env):
        index = import_test_module()
        assert index._rename_brier_score_key(None) is None
        assert index._rename_brier_score_key({}) == {}

    def test_preserves_existing_brier_key(self, mock_env):
        """If the payload already has ``brier`` (e.g. from an older codepath),
        don't clobber it with the (possibly stale) ``brier_score`` value."""
        index = import_test_module()
        cm = {
            "overall": {
                "brier": {"value": 0.5},
                "brier_score": {"value": 0.9},  # would clobber if we didn't guard
            },
        }
        out = index._rename_brier_score_key(cm)
        assert out["overall"]["brier"] == {"value": 0.5}


@pytest.mark.unit
class TestRunLevelCountsFromRows:
    """Regression: run-level top-level metrics come from row-level
    ``field_comparisons`` across every document, not from Stickler's
    ``aggregate_from_comparisons(...).metrics`` (which is item-level and
    hides leaf failures inside Hungarian-paired list items — issue #625).
    """

    def test_flat_all_pass_matches_row_count(self, mock_env):
        """Two flat scalars, both correct → 2 tp, 0 failures."""
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "field_path": "a",
                        "match": True,
                        "expected_value": "x",
                        "actual_value": "x",
                    },
                    {
                        "field_path": "b",
                        "match": True,
                        "expected_value": "y",
                        "actual_value": "y",
                    },
                ]
            }
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["tp"] == 2
        assert m["fd"] == m["fa"] == m["fn"] == m["fp"] == 0
        assert m["cm_precision"] == 1.0
        assert m["cm_accuracy"] == 1.0
        assert m["cm_f1"] == 1.0

    def test_case5_list_kept_but_leaves_wrong(self, mock_env):
        """CASE 5 — every list item Hungarian-paired but 4 of 10 leaves are
        wrong. Under Stickler's item-level rollup this reads as 100%
        precision; row-level correctly reports precision=0.60."""
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    # Item [0] both leaves right.
                    {
                        "field_path": "Items[0].name",
                        "match": True,
                        "expected_value": "A",
                        "actual_value": "A",
                    },
                    {
                        "field_path": "Items[0].amount",
                        "match": True,
                        "expected_value": 1.0,
                        "actual_value": 1.0,
                    },
                    # Items [1..4]: name wrong, amount right.
                    {
                        "field_path": "Items[1].name",
                        "match": False,
                        "expected_value": "B",
                        "actual_value": "Foo",
                    },
                    {
                        "field_path": "Items[1].amount",
                        "match": True,
                        "expected_value": 2.0,
                        "actual_value": 2.0,
                    },
                    {
                        "field_path": "Items[2].name",
                        "match": False,
                        "expected_value": "C",
                        "actual_value": "Bar",
                    },
                    {
                        "field_path": "Items[2].amount",
                        "match": True,
                        "expected_value": 3.0,
                        "actual_value": 3.0,
                    },
                    {
                        "field_path": "Items[3].name",
                        "match": False,
                        "expected_value": "D",
                        "actual_value": "Baz",
                    },
                    {
                        "field_path": "Items[3].amount",
                        "match": True,
                        "expected_value": 4.0,
                        "actual_value": 4.0,
                    },
                    {
                        "field_path": "Items[4].name",
                        "match": False,
                        "expected_value": "E",
                        "actual_value": "Qux",
                    },
                    {
                        "field_path": "Items[4].amount",
                        "match": True,
                        "expected_value": 5.0,
                        "actual_value": 5.0,
                    },
                ]
            }
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["tp"] == 6
        assert m["fd"] == 4
        assert m["fp"] == 4
        assert m["fa"] == 0
        assert m["fn"] == 0
        assert m["cm_precision"] == pytest.approx(0.6)
        assert m["cm_f1"] == pytest.approx(0.75)
        assert m["cm_accuracy"] == pytest.approx(0.6)

    def test_four_of_five_rejected_list(self, mock_env):
        """4-of-5 items entirely wrong (both leaves wrong per item).
        Stickler still emits leaf rows for the paired items — 10 rows,
        2 tp + 8 fd → precision = 0.20."""
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "field_path": "Items[0].name",
                        "match": True,
                        "expected_value": "A",
                        "actual_value": "A",
                    },
                    {
                        "field_path": "Items[0].amount",
                        "match": True,
                        "expected_value": 1.0,
                        "actual_value": 1.0,
                    },
                ]
                + [
                    {
                        "field_path": f"Items[{i}].name",
                        "match": False,
                        "expected_value": "GT",
                        "actual_value": "PRED",
                    }
                    for i in range(1, 5)
                ]
                + [
                    {
                        "field_path": f"Items[{i}].amount",
                        "match": False,
                        "expected_value": 1.0,
                        "actual_value": 99.0,
                    }
                    for i in range(1, 5)
                ]
            }
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["tp"] == 2
        assert m["fd"] == 8
        assert m["cm_precision"] == pytest.approx(0.2)

    def test_missing_fields_count_as_fn(self, mock_env):
        """A row with ``match=False``, expected present, actual absent → fn."""
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "field_path": "Items[0]",
                        "match": False,
                        "expected_value": {"n": "A"},
                        "actual_value": None,
                    },
                    {
                        "field_path": "Items[1]",
                        "match": False,
                        "expected_value": {"n": "B"},
                        "actual_value": None,
                    },
                ]
            }
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["fn"] == 2
        assert m["tp"] == m["fd"] == m["fa"] == 0
        assert m["cm_recall"] == 0.0

    def test_extra_fields_count_as_fa(self, mock_env):
        """A row with ``match=False``, expected absent, actual present → fa."""
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "field_path": "Items[]",
                        "match": False,
                        "expected_value": None,
                        "actual_value": {"n": "X"},
                    },
                ]
            }
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["fa"] == 1
        assert m["fp"] == 1

    def test_multi_leaf_extra_item_leaf_normalized_fa(self, mock_env):
        """Hallucinated-item row weighted by leaf count on the FA side.

        Bob's test-coverage finding: ``test_extra_fields_count_as_fa`` above
        uses a single-leaf value so ``_row_weight`` returns 1 trivially and
        the leaf-normalization on the fa side isn't covered. This case
        pins the multi-leaf shape: a 3-leaf hallucinated item contributes
        3 fa (leaf-normalized), not 1.
        """
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "expected_key": "Items[]",
                        "match": False,
                        "expected_value": None,
                        "actual_value": {"name": "X", "amount": 99, "unit": "kg"},
                    },
                ]
            }
        ]
        m = index._run_level_counts_from_rows(docs)
        # 3 leaves in the hallucinated item → 3 fa, not 1
        assert m["fa"] == 3
        assert m["fp"] == 3
        assert m["tp"] == m["fd"] == m["fn"] == 0

    def test_empty_field_pair_counts_as_tn(self, mock_env):
        """Both sides empty and matched → tn (correctly-empty field)."""
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "field_path": "notes",
                        "match": True,
                        "expected_value": None,
                        "actual_value": None,
                    },
                ]
            }
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["tn"] == 1
        assert m["tp"] == 0

    def test_rows_aggregate_across_multiple_documents(self, mock_env):
        """Across two docs: 3 tp + 1 fd → precision = 3/4, F1 = 6/7."""
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "field_path": "a",
                        "match": True,
                        "expected_value": "x",
                        "actual_value": "x",
                    },
                    {
                        "field_path": "b",
                        "match": False,
                        "expected_value": "y",
                        "actual_value": "z",
                    },
                ]
            },
            {
                "field_comparisons": [
                    {
                        "field_path": "a",
                        "match": True,
                        "expected_value": "x",
                        "actual_value": "x",
                    },
                    {
                        "field_path": "b",
                        "match": True,
                        "expected_value": "y",
                        "actual_value": "y",
                    },
                ]
            },
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["tp"] == 3
        assert m["fd"] == 1
        assert m["cm_precision"] == pytest.approx(0.75)

    def test_no_comparison_results(self, mock_env):
        """Zero documents → all zeros, no ZeroDivisionError."""
        index = import_test_module()
        m = index._run_level_counts_from_rows([])
        for k in ("tp", "fa", "fd", "fp", "tn", "fn"):
            assert m[k] == 0
        for k in ("cm_precision", "cm_recall", "cm_f1", "cm_accuracy"):
            assert m[k] == 0.0

    def test_empty_containers_treated_as_absent_values(self, mock_env):
        """A ``match=True`` row with `expected_value=[]` and `actual_value=[]`
        is a **correctly-empty** field (tn), NOT a correct-hit (tp). Same for
        `""` and `{}`. Similarly, `match=False` with `actual=[]` must land in
        `fn` (missed), not `fd` (wrong-value). Guards against a semantic
        classifier drift that would inflate precision when a schema legitimately
        includes empty containers as valid absent values.

        Under leaf-weighting (finding 1 from #625 adversarial review), a row
        with a structured non-None side is weighted by its leaf count — so
        ``expected=["a","b"], actual=[]`` (2-leaf expected, missing) contributes
        2 fn, not 1. Empty containers stay weight-1 (min-1 floor).
        """
        index = import_test_module()
        docs = [
            {
                "field_comparisons": [
                    {
                        "expected_key": "notes",
                        "match": True,
                        "expected_value": [],
                        "actual_value": [],
                    },
                    {
                        "expected_key": "tags",
                        "match": True,
                        "expected_value": {},
                        "actual_value": {},
                    },
                    {
                        "expected_key": "attrs",
                        "match": True,
                        "expected_value": "",
                        "actual_value": "",
                    },
                    {
                        "expected_key": "items",
                        "match": False,
                        "expected_value": ["a", "b"],
                        "actual_value": [],
                    },
                ]
            },
        ]
        m = index._run_level_counts_from_rows(docs)
        # Three empty-empty True rows → tn=3 (each weight-1 by min-1 floor)
        assert m["tn"] == 3
        assert m["tp"] == 0
        # False row with expected=["a","b"] (2 leaves) missing → fn=2 leaf-normalized
        assert m["fn"] == 2
        assert m["fd"] == 0

    def test_none_document_is_skipped(self, mock_env):
        """A None entry in the input list is safely ignored."""
        index = import_test_module()
        docs = [
            None,  # tolerated
            {
                "field_comparisons": [
                    {
                        "field_path": "a",
                        "match": True,
                        "expected_value": "x",
                        "actual_value": "x",
                    },
                ]
            },
        ]
        m = index._run_level_counts_from_rows(docs)
        assert m["tp"] == 1


@pytest.mark.unit
class TestRunLevelRowAggregates:
    """Direct coverage for ``_run_level_row_aggregates`` — the fused single-
    pass helper actually invoked by ``_transform_stickler_metrics``. The
    individual ``_run_level_counts_from_rows`` and
    ``_run_level_field_metrics_from_rows`` helpers are exercised elsewhere
    but production only reaches the fused variant, so its own behavior
    needs to be pinned (finding 5 from #625 xhigh review — the helper was
    dark to the test suite before this class was added).
    """

    def test_returns_matching_top_metrics_and_field_breakdown(self, mock_env):
        """Fused helper must return the SAME top-level and per-field
        numbers the individual helpers do on the same input, or the
        production dashboard's top-level and per-field views drift
        (issue #625 root cause at a different layer).
        """
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "doc-a", "section_id": "s0"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0].name",
                        "match": True,
                        "expected_value": "Alice",
                        "actual_value": "Alice",
                    },
                    {
                        "field_path": "Items[0].amount",
                        "match": False,
                        "expected_value": "10",
                        "actual_value": "99",
                    },
                    {
                        "field_path": "customer_id",
                        "match": True,
                        "expected_value": "C1",
                        "actual_value": "C1",
                    },
                ],
            }
        ]

        top, per_field = index._run_level_row_aggregates(docs)

        assert top == index._run_level_counts_from_rows(docs)
        assert per_field == index._run_level_field_metrics_from_rows(docs)

    def test_top_level_reflects_leaf_failures_inside_kept_list_items(self, mock_env):
        """CASE 5 through the fused helper: an Items[0] Hungarian-paired
        with one right leaf and one wrong leaf reports precision 0.5,
        matching row-level semantics."""
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "d", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0].name",
                        "match": True,
                        "expected_value": "Alice",
                        "actual_value": "Alice",
                    },
                    {
                        "field_path": "Items[0].amount",
                        "match": False,
                        "expected_value": "10",
                        "actual_value": "99",
                    },
                ],
            }
        ]
        top, _ = index._run_level_row_aggregates(docs)
        assert top["tp"] == 1
        assert top["fd"] == 1
        assert top["cm_precision"] == pytest.approx(0.5)

    def test_field_metrics_bucket_by_collapsed_path(self, mock_env):
        """Per-field breakdown collapses list indices — ``Items[3].name``
        and ``Items[7].name`` land in one bucket keyed ``Items.name`` so
        the run-level table shows one row per attribute, not per index."""
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "d", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[3].name",
                        "match": True,
                        "expected_value": "A",
                        "actual_value": "A",
                    },
                    {
                        "field_path": "Items[7].name",
                        "match": True,
                        "expected_value": "B",
                        "actual_value": "B",
                    },
                ],
            }
        ]
        _, per_field = index._run_level_row_aggregates(docs)
        assert "Items.name" in per_field
        assert per_field["Items.name"]["tp"] == 2

    def test_synthesizes_parent_bucket_for_structured_children(self, mock_env):
        """A list of structured items emits ``Items.name`` and
        ``Items.amount`` leaf buckets and synthesizes ``Items`` as the
        sum, so the UI's expand/collapse tree still has a row at the
        parent level."""
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "d", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0].name",
                        "match": True,
                        "expected_value": "A",
                        "actual_value": "A",
                    },
                    {
                        "field_path": "Items[0].amount",
                        "match": True,
                        "expected_value": "1",
                        "actual_value": "1",
                    },
                ],
            }
        ]
        _, per_field = index._run_level_row_aggregates(docs)
        assert per_field["Items"]["tp"] == 2

    def test_scalar_collision_accumulates_into_parent_bucket(self, mock_env):
        """Cross-schema name collision (scalar ``Items`` in one schema
        vs structured ``Items[].name`` in another): parent ``Items``
        bucket now ACCUMULATES both the scalar's fd AND the structured
        descendants' counts — the parent = sum of all rows that ended
        up under it, regardless of schema. Previous preserve-scalar
        behavior recreated the exact parent-vs-drilldown contradiction
        #625 exists to fix (parent ✓ while drilldown showed red)."""
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "d1", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items",
                        "match": False,
                        "expected_value": "X",
                        "actual_value": "Y",
                    }
                ],
            },
            {
                "_idp_source": {"doc_key": "d2", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0].name",
                        "match": True,
                        "expected_value": "A",
                        "actual_value": "A",
                    },
                ],
            },
        ]
        _, per_field = index._run_level_row_aggregates(docs)
        # Parent Items = scalar's fd (1) + structured Items.name's tp (1).
        assert per_field["Items"]["fd"] == 1
        assert per_field["Items"]["tp"] == 1
        assert per_field["Items.name"]["tp"] == 1

    def test_collision_warning_reflects_accumulate_behavior(self, mock_env, caplog):
        """Regression pin: the collision-detected WARN log must
        describe ACCUMULATE semantics (parent = sum of both schemas'
        counts), not the earlier PRESERVE semantics ("shows only the
        scalar schema's counts"). A stale message would mislead
        operators inspecting CloudWatch."""
        import logging as _logging

        index = import_test_module()
        # Reset the module-level dedup so this test's WARN fires
        # regardless of prior tests in the same session.
        index._seen_collision_names.clear()
        docs = [
            {
                "_idp_source": {"doc_key": "d1", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items",
                        "match": False,
                        "expected_value": "X",
                        "actual_value": "Y",
                    }
                ],
            },
            {
                "_idp_source": {"doc_key": "d2", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0].name",
                        "match": True,
                        "expected_value": "A",
                        "actual_value": "A",
                    }
                ],
            },
        ]
        # The Lambda module is loaded via sys.path shim so its
        # ``__name__`` is ``"index"``; use that (or drop the kwarg)
        # rather than the dotted path.
        with caplog.at_level(_logging.WARNING, logger="index"):
            index._run_level_row_aggregates(docs)
        collision_warns = [
            r for r in caplog.records if "name collision" in r.getMessage().lower()
        ]
        assert collision_warns, "expected the collision WARN to fire"
        msg = collision_warns[0].getMessage()
        # New behavior: the parent accumulates from BOTH schemas.
        assert "accumulates counts" in msg or "sum of its children" in msg, (
            f"WARN message must describe the new accumulate behavior; got: {msg}"
        )
        # Old (misleading) claims must NOT appear.
        assert "skipped" not in msg.lower(), (
            f"WARN message still claims synthesis was skipped: {msg}"
        )
        assert "shows only the scalar" not in msg, (
            f"WARN message still claims parent shows only scalar counts: {msg}"
        )

    def test_empty_input_returns_zero_metrics(self, mock_env):
        """Empty comparison_results returns 0 counts and 0.0 derived
        metrics — no crash on a run with no documents (rare but must
        not throw)."""
        index = import_test_module()
        top, per_field = index._run_level_row_aggregates([])
        assert top["tp"] == top["fp"] == top["fn"] == 0
        assert top["cm_precision"] == 0.0
        assert per_field == {}

    def test_zero_denom_top_level_metrics_all_none(self, mock_env):
        """Regression pin (#625 close-4-blockers): ``overall_accuracy``,
        ``precision``, ``recall``, ``f1_score``, ``false_alarm_rate``,
        ``false_discovery_rate`` all return ``None`` on zero-denominator
        so Athena IS NULL predicates read them uniformly. Earlier
        versions mixed 0.0 (some fields) and None (others)."""
        index = import_test_module()
        # All-zero metrics dict — every derived rate has zero denom.
        empty_counts = {
            "tp": 0,
            "fa": 0,
            "fd": 0,
            "fp": 0,
            "tn": 0,
            "fn": 0,
        }
        assert index._optional_accuracy(empty_counts) is None
        assert index._optional_precision(empty_counts) is None
        assert index._optional_recall(empty_counts) is None
        assert index._optional_f1(empty_counts) is None
        assert index._calculate_false_alarm_rate(empty_counts) is None
        assert index._calculate_false_discovery_rate(empty_counts) is None

    def test_stickler_failure_preserves_excluded_doc_keys(self, mock_env):
        """Regression pin: if Stickler's aggregation raises, the
        outer-except path must still fold in ``excluded_doc_keys``
        and ``graded_packet_metrics`` — otherwise the failure path
        silently loses the doc-list info operators need to
        investigate (finding from #625 self-review — the failure
        path was inconsistent with the empty-input path)."""
        index = import_test_module()

        # Patch _load_comparison_results to return docs + excluded keys,
        # then patch aggregate_from_comparisons to raise.
        with (
            patch.object(index, "_load_comparison_results") as mock_load,
            patch(
                "stickler.structured_object_evaluator.bulk_structured_model_evaluator.aggregate_from_comparisons",
                side_effect=RuntimeError("boom"),
            ),
        ):
            mock_load.return_value = (
                [{"field_comparisons": [], "_idp_source": {}}],  # one comparison_result
                {"doc-a.pdf": 0.9},  # doc_weighted_scores
                {"doc-a.pdf": {"final_score": 0.9}},  # doc_graded_packet_scores
                ["excluded-b.pdf", "excluded-c.pdf"],  # excluded_doc_keys
                {},  # doc_classification_errors
            )
            result = index.aggregate_test_run_with_stickler("test-run-1", "test-table")

        # Must still surface the excluded docs — the whole point of
        # this branch's consistency with the empty-input path.
        assert result.get("excluded_documents") == [
            "excluded-b.pdf",
            "excluded-c.pdf",
        ]
        assert result.get("excluded_document_count") == 2
        # And graded_packet_metrics folded in.
        assert "graded_packet_metrics" in result

    def test_missing_output_bucket_degrades_instead_of_raising(self, mock_env):
        """The path that had no test, which is why it broke.

        ``_load_comparison_results`` returns a fixed-width tuple that the caller
        unpacks positionally. When ``doc_classification_errors`` was added, the success
        path, the type annotation and the unpack were all widened to five and this early
        return was left at four — so a function with no OUTPUT_BUCKET raised
        ``ValueError: not enough values to unpack`` on the unpack instead of logging the
        misconfiguration and returning empties. Nothing failed, because nothing came
        through here.

        Pinned on the arity rather than the values: the point is that every exit from
        this helper stays the same width as the annotation.
        """
        index = import_test_module()

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OUTPUT_BUCKET", None)
            result = index._load_comparison_results("test-run-1", "test-table")

        assert len(result) == 5
        comparison_results, weighted, graded, excluded, classification_errors = result
        assert comparison_results == []
        assert weighted == {}
        assert graded == {}
        assert excluded == []
        assert classification_errors == {}

    def test_top_equals_sum_of_per_field_on_mixed_shape_row(self, mock_env):
        """Structural invariant: on a row whose value shape mixes
        BARE SCALARS, EMPTY CONTAINERS, and POPULATED CONTAINERS, the
        top-level counts equal the sum of leaf per-field bucket counts.
        This is the trickiest case for ``_row_leaves`` +
        ``_scalar_positional_count`` interaction — the invariant would
        break if one enumeration path counted a slot the other missed
        (finding from #625 — the class of bug this whole branch
        exists to eliminate)."""
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "d", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0]",
                        "match": False,
                        # Mixed: 1 bare scalar, 1 empty container,
                        # 1 populated container (contributes dotted path).
                        "expected_value": ["a", {}, {"x": 1}],
                        "actual_value": None,
                    }
                ],
            }
        ]
        top, per_field = index._run_level_row_aggregates(docs)
        # Structural invariant: top-level == sum of ROOT-LEVEL per-field
        # buckets (those with no ``.`` in the key). Synthesized parent
        # buckets aggregate ALL descendants including any filtered
        # ``__positional__`` sub-buckets, so this is the correct
        # equality to assert (summing terminal-leaf dotted buckets
        # would MISS the positional contribution the API response
        # deliberately hides).
        for bucket in ("tp", "fa", "fd", "tn", "fn"):
            root_sum = sum(v[bucket] for k, v in per_field.items() if "." not in k)
            assert top[bucket] == root_sum, (
                f"top[{bucket}]={top[bucket]} but root-level sum={root_sum} "
                f"(per_field keys: {sorted(per_field.keys())})"
            )

    def test_top_and_per_field_match_on_different_leaf_counts_per_side(self, mock_env):
        """Top-level and per-field counts must AGREE when expected and
        actual have DIFFERENT leaf counts.

        Setup: an ``fa`` row where the expected side is empty (``{}``, 0
        leaves) and the actual side is a 3-key hallucination.

        Before this fix (finding from #625 review-effort code review):
          * Top-level weight = max(0, 3) = 3 → adds fa=3 at top.
          * Per-field spread picked ``exp if exp is not None else act``
            = empty ``{}`` → no leaves → single ``_add(Items, "fa", 3)``.
            So per-field ``Items`` = 3, but summed across children = 0.

        The fix: per-field spread picks the SAME side ``_row_weight``
        picks (the one with more leaves). Both sides now enumerate the
        3-leaf actual → per-field sum = top-level.
        """
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "d", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0]",
                        "match": False,
                        "expected_value": {},
                        "actual_value": {"x": 1, "y": 2, "z": 3},
                    }
                ],
            }
        ]
        top, per_field = index._run_level_row_aggregates(docs)
        # Sum the leaf buckets' fa (parent bucket is synthesized last)
        leaf_fa = sum(v["fa"] for k, v in per_field.items() if "." in k)
        assert top["fa"] == leaf_fa
        assert top["fa"] == 3

    def test_three_level_collision_accumulates_into_all_ancestors(self, mock_env):
        """Deeper-tree cross-schema collision now ACCUMULATES rather than
        preserving the scalar in isolation. Setup: schema A has scalar
        ``Items``; schema B has ``Items[i].line.qty``. Buckets are
        ``Items`` (scalar) and ``Items.line.qty`` (leaf).

        Expected result: each ancestor bucket = sum of everything
        beneath it (including any pre-existing scalar bucket at that
        level). Parent-vs-drilldown contradictions are impossible by
        construction: a red row in the drilldown always reflects in
        every ancestor's counts.

        * ``Items``          — scalar fd (1) + qty tp (1) = {fd:1, tp:1}
        * ``Items.line``     — synthesized from qty = {tp:1}
        * ``Items.line.qty`` — leaf = {tp:1}
        """
        index = import_test_module()
        docs = [
            {
                "_idp_source": {"doc_key": "d1", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items",
                        "match": False,
                        "expected_value": "X",
                        "actual_value": "Y",
                    }
                ],
            },
            {
                "_idp_source": {"doc_key": "d2", "section_id": "s"},
                "field_comparisons": [
                    {
                        "field_path": "Items[0].line.qty",
                        "match": True,
                        "expected_value": "5",
                        "actual_value": "5",
                    },
                ],
            },
        ]
        _, per_field = index._run_level_row_aggregates(docs)
        assert per_field["Items"]["fd"] == 1
        assert per_field["Items"]["tp"] == 1  # scalar's fd + qty's tp folded in
        assert per_field["Items.line"]["tp"] == 1
        assert per_field["Items.line.qty"]["tp"] == 1


@pytest.mark.unit
class TestVersionDriftWarning:
    """Version-stamp gate: on rolling deploy or after a Stickler shape change,
    a v1.0 payload read by v2.0 code (or vice-versa) fires a soft-gate warning
    so operators know before aggregation numbers silently corrupt. Warning is
    rate-limited: once per unique payload version per run, not per document —
    otherwise a historical S3 test set on a new stack would flood CloudWatch
    (findings 9 + 10 from #625 adversarial review).
    """

    def _one_doc_payload(self, version: str = "2.0") -> dict:
        return {
            "stickler_result_version": version,
            "section_results": [
                {
                    "stickler_comparison_result": {
                        "field_scores": {"a": 1.0},
                        "overall_score": 1.0,
                        "field_comparisons": [
                            {
                                "expected_key": "a",
                                "match": True,
                                "expected_value": "x",
                                "actual_value": "x",
                            }
                        ],
                        "confusion_matrix": {"aggregate": {"tp": 1}},
                    }
                }
            ],
            "overall_metrics": {"weighted_overall_score": 1.0},
        }

    def _run_loader(self, index, payloads_by_doc, caplog):
        """Exercise load_document_results by mocking dynamodb + S3 loader."""
        import logging

        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {
                    "PK": f"doc#run#{doc}",
                    "ObjectKey": f"run/{doc}",
                    "EvaluationStatus": "COMPLETED",
                    "EvaluationReportUri": f"s3://b/{doc}/evaluation/report.md",
                }
                for doc in payloads_by_doc
            ]
        }

        def _load(uri):
            for doc, payload in payloads_by_doc.items():
                if doc in uri:
                    return payload
            return {}

        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = _record_run_files(table, "run")
            with patch.object(index, "_load_s3_json", side_effect=_load):
                with caplog.at_level(logging.WARNING):
                    index._load_comparison_results("run", "test-table")

    def test_drift_warning_fires_on_v1_payload(self, mock_env, caplog):
        """A payload stamped ``1.0`` while code expects ``2.0`` fires a warning."""
        index = import_test_module()
        # Two v1.0-stamped documents — expect ONE warning (rate-limited)
        payloads = {
            "d1": self._one_doc_payload(version="1.0"),
            "d2": self._one_doc_payload(version="1.0"),
        }
        self._run_loader(index, payloads, caplog)
        drift_records = [
            r
            for r in caplog.records
            if "stickler_result_version mismatch" in r.message.lower()
            or "stickler_result_version mismatch" in r.getMessage().lower()
        ]
        assert len(drift_records) == 1, (
            "expected ONE drift warning across two v1.0 payloads (rate-limited); "
            f"got {len(drift_records)}: {[r.getMessage() for r in drift_records]}"
        )
        assert "1.0" in drift_records[0].getMessage()

    def test_drift_warning_silent_on_current_version(self, mock_env, caplog):
        """A payload stamped with the current version fires no warning."""
        index = import_test_module()
        from idp_common.evaluation.contract import STICKLER_RESULT_VERSION

        payloads = {"d1": self._one_doc_payload(version=STICKLER_RESULT_VERSION)}
        self._run_loader(index, payloads, caplog)
        drift_records = [
            r
            for r in caplog.records
            if "stickler_result_version mismatch" in r.getMessage().lower()
        ]
        assert drift_records == [], (
            f"expected no drift warnings; got: {[r.getMessage() for r in drift_records]}"
        )

    def test_drift_warning_silent_when_stamp_missing(self, mock_env, caplog):
        """Legacy payload with no stamp is tolerated (soft gate)."""
        index = import_test_module()
        payload = self._one_doc_payload()
        del payload["stickler_result_version"]
        self._run_loader(index, {"d1": payload}, caplog)
        drift_records = [
            r
            for r in caplog.records
            if "stickler_result_version mismatch" in r.getMessage().lower()
        ]
        assert drift_records == [], (
            "missing stamp should be tolerated (soft gate), not warn: "
            f"got {[r.getMessage() for r in drift_records]}"
        )


class TestConfidenceCurveRecording:
    """`_record_confidence_curve` folds a scoring run into the review estimator.

    A scoring run is the only source that measures the high-confidence range human
    review never opens, so it is what lets an estimate call itself "measured" — and
    what makes it dangerous when the run is not independent of the labels.
    """

    BINS = [{"bin_start": 0.9, "bin_end": 1.0, "count": 10, "accuracy": 0.99}]

    def _run(self, index, items, result=None, jobs=None):
        """Invoke the recorder against a fake table; return the CurveStore calls.

        ``jobs`` are the set's labeljob# items, which is how the guard discovers
        every config that drafted labels rather than only the newest.
        """
        recorded = []
        fingerprints = []
        # Exposed for the #698 test: the run item's ConfidenceFingerprint must
        # reach the store beside the config version.
        self.last_fingerprints = fingerprints

        class FakeTable:
            def get_item(self, Key):  # noqa: N803 — boto3 kwarg name
                item = items.get((Key["PK"], Key["SK"]))
                return {"Item": item} if item else {}

            def query(self, **kwargs):
                return {"Items": list(jobs or [])}

        class FakeStore:
            def __init__(self, _table):
                pass

            def add_ece_bins(
                self, test_set_id, bins, config_version=None, fingerprint=None
            ):
                recorded.append((test_set_id, bins, config_version))
                fingerprints.append(fingerprint)
                return len(bins)

        payload = (
            result
            if result is not None
            else {"confidence_metrics": {"overall": {"ece": {"bins": self.BINS}}}}
        )
        with (
            patch.object(index.dynamodb, "Table", lambda _n: FakeTable()),
            patch("idp_common.evaluation.curve_store.CurveStore", FakeStore),
        ):
            index._record_confidence_curve("run-2", "tracking", payload)
        return recorded

    def test_passes_the_runs_confidence_fingerprint_to_the_store(self, mock_env):
        """#698: the run item carries the revision fingerprint the test runner
        stamped; the scoring observation must be keyed by it as well as the
        configuration, or scoring and review observations land on different
        curves."""
        index = import_test_module()
        recorded = self._run(
            index,
            {
                ("testrun#run-2", "metadata"): {
                    "TestSetId": "ts1",
                    "ConfigVersion": "v2",
                    "ConfidenceFingerprint": "abc123",
                },
                ("testset#ts1", "metadata"): {"labelState": "labeled"},
            },
        )
        assert recorded == [("ts1", self.BINS, "v2")]
        assert self.last_fingerprints == ["abc123"]

    def test_records_a_run_scored_against_reviewed_labels(self, mock_env):
        index = import_test_module()
        recorded = self._run(
            index,
            {
                ("testrun#run-2", "metadata"): {
                    "TestSetId": "ts1",
                    "ConfigVersion": "v2",
                },
                ("testset#ts1", "metadata"): {
                    "labelState": "labeled",
                    "labelJobId": "run-1",
                },
                ("testrun#run-1", "metadata"): {"ConfigVersion": "v1"},
            },
            jobs=[{"jobId": "run-1"}],
        )
        assert recorded == [("ts1", self.BINS, "v2")]

    def test_refuses_a_run_scored_against_labels_its_own_config_drafted(self, mock_env):
        """The self-comparison case: extraction reproduces its own draft.

        Folding this in reports near-perfect accuracy for labels nobody checked —
        "99% accuracy, measured on this test set" — which is the false confidence
        the quality tiers exist to prevent.
        """
        index = import_test_module()
        recorded = self._run(
            index,
            {
                ("testrun#run-2", "metadata"): {
                    "TestSetId": "ts1",
                    "ConfigVersion": "v1",
                },
                ("testset#ts1", "metadata"): {
                    "labelState": "draft",
                    "labelJobId": "run-1",
                },
                ("testrun#run-1", "metadata"): {"ConfigVersion": "v1"},
            },
            jobs=[{"jobId": "run-1"}],
        )
        assert recorded == []

    def test_records_a_different_config_against_the_same_drafts(self, mock_env):
        """Scoring config B against config A's drafts is a real measurement."""
        index = import_test_module()
        recorded = self._run(
            index,
            {
                ("testrun#run-2", "metadata"): {
                    "TestSetId": "ts1",
                    "ConfigVersion": "v2",
                },
                ("testset#ts1", "metadata"): {
                    "labelState": "draft",
                    "labelJobId": "run-1",
                },
                ("testrun#run-1", "metadata"): {"ConfigVersion": "v1"},
            },
            jobs=[{"jobId": "run-1"}],
        )
        assert recorded == [("ts1", self.BINS, "v2")]

    def test_records_once_labels_have_been_reviewed(self, mock_env):
        """Same config, but a human has confirmed the labels — no longer circular."""
        index = import_test_module()
        recorded = self._run(
            index,
            {
                ("testrun#run-2", "metadata"): {
                    "TestSetId": "ts1",
                    "ConfigVersion": "v1",
                },
                ("testset#ts1", "metadata"): {
                    "labelState": "labeled",
                    "labelJobId": "run-1",
                },
                ("testrun#run-1", "metadata"): {"ConfigVersion": "v1"},
            },
            jobs=[{"jobId": "run-1"}],
        )
        assert recorded == [("ts1", self.BINS, "v1")]

    def test_a_non_test_set_run_records_nothing(self, mock_env):
        index = import_test_module()
        assert self._run(index, {("testrun#run-2", "metadata"): {}}) == []

    def test_no_ece_bins_records_nothing(self, mock_env):
        index = import_test_module()
        assert self._run(index, {}, result={"confidence_metrics": {}}) == []

    def test_a_store_failure_never_fails_aggregation(self, mock_env):
        """The curve serves a different feature; the dashboard must still update."""
        index = import_test_module()

        class Boom:
            def __init__(self, _t):
                pass

            def add_ece_bins(self, *a, **k):
                raise RuntimeError("dynamo down")

        class FakeTable:
            def get_item(self, Key):  # noqa: N803
                return {"Item": {"TestSetId": "ts1", "ConfigVersion": "v2"}}

        with (
            patch.object(index.dynamodb, "Table", lambda _n: FakeTable()),
            patch("idp_common.evaluation.curve_store.CurveStore", Boom),
        ):
            index._record_confidence_curve(
                "run-2",
                "tracking",
                {"confidence_metrics": {"overall": {"ece": {"bins": self.BINS}}}},
            )

    def test_a_reextract_under_another_config_does_not_un_gate_the_guard(
        self, mock_env
    ):
        """The set's pointer names the newest job, which may be a one-doc re-extract.

        Config v1 drafted the whole set; one document was later re-extracted under
        v2, moving the pointer. Scoring v1 is still measuring v1 against its own
        output for every other document, so it must stay refused.
        """
        index = import_test_module()
        recorded = self._run(
            index,
            {
                ("testrun#run-2", "metadata"): {
                    "TestSetId": "ts1",
                    "ConfigVersion": "v1",
                },
                ("testset#ts1", "metadata"): {
                    "labelState": "draft",
                    "labelJobId": "run-reextract",
                },
                ("testrun#run-1", "metadata"): {"ConfigVersion": "v1"},
                ("testrun#run-reextract", "metadata"): {"ConfigVersion": "v2"},
            },
            jobs=[{"jobId": "run-1"}, {"jobId": "run-reextract"}],
        )
        assert recorded == [], "v1 was folded in against labels v1 drafted"

    def test_an_unreadable_job_list_fails_open(self, mock_env):
        """A transient read error must not silently stop the estimator measuring.

        Missing a refusal is recoverable (reset the curve); dropping every
        observation is a feature that never leaves "prior".
        """
        index = import_test_module()
        recorded = []

        class FakeTable:
            def get_item(self, Key):  # noqa: N803
                return {
                    "Item": {
                        "TestSetId": "ts1",
                        "ConfigVersion": "v1",
                        "labelState": "draft",
                    }
                }

            def query(self, **kwargs):
                raise RuntimeError("dynamo down")

        class FakeStore:
            def __init__(self, _t):
                pass

            def add_ece_bins(
                self, test_set_id, bins, config_version=None, fingerprint=None
            ):
                recorded.append((test_set_id, config_version))
                return len(bins)

        with (
            patch.object(index.dynamodb, "Table", lambda _n: FakeTable()),
            patch("idp_common.evaluation.curve_store.CurveStore", FakeStore),
        ):
            index._record_confidence_curve(
                "run-2",
                "tracking",
                {"confidence_metrics": {"overall": {"ece": {"bins": self.BINS}}}},
            )
        assert recorded == [("ts1", "v1")]


class TestDraftingRunsMatchTheResolver:
    """#1757: the self-measurement guard reads the same drafting runs as the
    test-set resolver (``idp_common.testset_label_jobs.drafting_run_ids``): the run
    an older pointer named when it has no job record, the pointer alone on a set
    with no job record, and no FAILED job, which drafted nothing."""

    def _record(self, items, jobs):
        return TestConfidenceCurveRecording()._run(
            import_test_module(), items, jobs=jobs
        )

    @staticmethod
    def _items(test_set, runs):
        items = {
            ("testrun#run-2", "metadata"): {"TestSetId": "ts1", "ConfigVersion": "v1"},
            ("testset#ts1", "metadata"): {"labelState": "draft", **test_set},
        }
        for run_id, version in runs.items():
            items[(f"testrun#{run_id}", "metadata")] = {"ConfigVersion": version}
        return items

    def test_the_run_an_older_pointer_named_is_a_drafting_run(self, mock_env):
        """v1 drafted the set before job records; one document was re-extracted
        under v2 since. Scoring v1 measures v1 against its own drafts."""
        recorded = self._record(
            self._items(
                {"labelJobId": "run-reextract"},
                {"run-legacy": "v1", "run-reextract": "v2"},
            ),
            jobs=[{"jobId": "run-reextract", "previousLabelJobId": "run-legacy"}],
        )
        assert recorded == []

    def test_the_older_pointer_is_read_from_the_oldest_job(self, mock_env):
        """The query returns jobs in key order, not creation order."""
        recorded = self._record(
            self._items(
                {"labelJobId": "run-b"},
                {"run-legacy": "v1", "run-a": "v2", "run-b": "v2"},
            ),
            jobs=[
                {"jobId": "run-a", "createdAt": "2026-01-02T00:00:00Z"},
                {
                    "jobId": "run-b",
                    "createdAt": "2026-01-01T00:00:00Z",
                    "previousLabelJobId": "run-legacy",
                },
            ],
        )
        assert recorded == []

    def test_every_page_of_jobs_is_read(self, mock_env):
        """The legacy run is named on the oldest job, which is on the second page."""
        index = import_test_module()
        pages = [
            {
                "Items": [{"jobId": "run-a", "createdAt": "2026-01-02T00:00:00Z"}],
                "LastEvaluatedKey": {"SK": "labeljob#run-a"},
            },
            {
                "Items": [
                    {
                        "jobId": "run-b",
                        "createdAt": "2026-01-01T00:00:00Z",
                        "previousLabelJobId": "run-legacy",
                    }
                ]
            },
        ]
        versions = {"run-legacy": "v0", "run-a": "v1", "run-b": "v2"}

        class PagedTable:
            def query(self, **kwargs):
                return pages[1 if "ExclusiveStartKey" in kwargs else 0]

            def get_item(self, Key):  # noqa: N803 — boto3 kwarg name
                run_id = Key["PK"].split("#", 1)[1]
                return {"Item": {"ConfigVersion": versions[run_id]}}

        assert index._drafting_config_versions(
            PagedTable(), "ts1", "run-a", "run-2"
        ) == {"v0", "v1", "v2"}

    def test_a_set_with_no_job_record_is_drafted_by_its_pointer(self, mock_env):
        recorded = self._record(
            self._items({"labelJobId": "run-1"}, {"run-1": "v1"}), jobs=[]
        )
        assert recorded == []

    def test_a_failed_job_did_not_draft_the_set(self, mock_env):
        """A re-extract under v1 that failed wrote no label, so scoring v1 against
        the v0 drafts is a real measurement."""
        recorded = self._record(
            self._items({"labelJobId": "run-f"}, {"run-0": "v0", "run-f": "v1"}),
            jobs=[{"jobId": "run-0"}, {"jobId": "run-f", "status": "FAILED"}],
        )
        assert recorded == [("ts1", TestConfidenceCurveRecording.BINS, "v1")]

    def test_the_scoring_run_itself_is_not_a_drafting_run(self, mock_env):
        recorded = self._record(
            self._items({"labelJobId": "run-2"}, {}), jobs=[{"jobId": "run-2"}]
        )
        assert recorded == [("ts1", TestConfidenceCurveRecording.BINS, "v1")]


class TestPerFieldAccuracyIntervals:
    """Per-field accuracy carries its sample size and margin.

    The point estimate alone cannot distinguish 100% on 3 observations from 100% on
    300, which is how a broken field hides inside a healthy overall score.
    """

    def test_interval_is_attached_from_the_existing_counts(self, mock_env):
        index = import_test_module()
        fields = {
            "invoice.total": {"tp": 90, "tn": 0, "fp": 5, "fn": 5, "cm_accuracy": 0.90},
        }
        out = index._with_accuracy_intervals(fields)
        m = out["invoice.total"]
        assert m["accuracy_observations"] == 100
        # Same denominator accuracy itself uses, so the interval qualifies the
        # number displayed beside it.
        assert m["accuracy_low"] < 0.90 < m["accuracy_high"]
        assert 0.05 < m["accuracy_margin"] < 0.07

    def test_a_small_sample_gets_a_visibly_wider_margin(self, mock_env):
        """The whole point: 9/10 and 900/1000 are both "90%"."""
        index = import_test_module()
        out = index._with_accuracy_intervals(
            {
                "few": {"tp": 9, "tn": 0, "fp": 0, "fn": 1},
                "many": {"tp": 900, "tn": 0, "fp": 0, "fn": 100},
            }
        )
        assert out["few"]["accuracy_margin"] > 5 * out["many"]["accuracy_margin"]
        assert out["few"]["accuracy_high"] <= 1.0

    def test_a_field_with_no_observations_gets_no_interval(self, mock_env):
        """Absent, not 0% — which would read as "always wrong"."""
        index = import_test_module()
        out = index._with_accuracy_intervals({"never_seen": {"tp": 0, "fn": 0}})
        assert "accuracy_observations" not in out["never_seen"]

    def test_non_dict_entries_and_payloads_are_left_alone(self, mock_env):
        index = import_test_module()
        assert index._with_accuracy_intervals(None) == {}
        out = index._with_accuracy_intervals({"weird": "not a dict"})
        assert out["weird"] == "not a dict"


@pytest.mark.unit
class TestAggregationConsumesRealStickler10Output:
    """The evaluation service's ``STICKLER_RESULT_VERSION`` bumped 2.0 → 3.0
    on the Stickler 1.0 upgrade. Section goldens verify Stickler's own
    per-section output shape didn't drift for IDP's uses. This class covers
    the DOWNSTREAM consumer that reads those blobs — the aggregation
    Lambda — against a real 1.0-shaped ``field_comparisons`` payload
    produced by running Stickler 1.0 against an AggregateObject schema.

    Without this, the "no drift" argument for the aggregation Lambda
    rests on manual code inspection rather than an executable assertion.
    The list_leaves_wrong_items_kept golden is the right fixture: it has
    Hungarian-paired items where every item was matched but leaves inside
    the matched items are wrong (the case Stickler's item-level rollup
    hides but IDP's row-level counting surfaces — issue #625).
    """

    GOLDEN_PATH = os.path.join(
        os.path.dirname(__file__),
        "evaluation",
        "fixtures",
        "section_goldens",
        "list_leaves_wrong_items_kept.golden.json",
    )

    def _load_golden(self):
        with open(self.GOLDEN_PATH) as f:
            return json.load(f)

    def test_field_comparisons_are_1_0_shaped(self, mock_env):
        """Fixture guard: the golden's ``field_comparisons`` rows carry
        the fields the aggregation Lambda reads (``field_path``, ``match``,
        ``expected_value``, ``actual_value``). If Stickler drops one of
        these keys in a future release, this test flags the shape drift
        before it silently zeroes the aggregation output.
        """
        golden = self._load_golden()
        rows = golden["stickler_comparison_result"]["field_comparisons"]
        assert rows, "golden must have field_comparisons rows"
        for row in rows:
            assert "field_path" in row
            assert "match" in row
            # ``expected_value`` and ``actual_value`` are read by the
            # aggregation's classification-error collector; ``match`` is
            # read by ``_run_level_row_aggregates``.
            assert "expected_value" in row
            assert "actual_value" in row

    def test_aggregation_matches_section_goldens_counts(self, mock_env):
        """The whole point of the migration: the aggregation Lambda's
        row-level counts over Stickler 1.0's ``field_comparisons`` must
        reproduce the section golden's ``metrics._stickler_counts`` —
        which was rebased on 1.0 and pins the "no drift" invariant. If
        Stickler 1.0 emits a different row shape or classification, the
        aggregation would see different counts and this assertion breaks
        the build rather than shipping a silent metric regression.
        """
        index = import_test_module()
        golden = self._load_golden()
        rows = golden["stickler_comparison_result"]["field_comparisons"]
        expected_counts = golden["metrics"]["_stickler_counts"]

        # Feed the golden's rows through the aggregation Lambda's
        # row-level counter as a single-document run. This is exactly
        # what happens end-to-end — the aggregation reads each doc's
        # ``stickler_comparison_result.field_comparisons`` and computes
        # top-level counts by classifying every leaf verdict.
        docs = [
            {
                "_idp_source": {"doc_key": "d", "section_id": "s"},
                "field_comparisons": rows,
            }
        ]
        top, _ = index._run_level_row_aggregates(docs)

        # The section-golden counter and the aggregation Lambda's counter
        # implement the SAME classification rule (row-level, not
        # Hungarian-rollup). They must agree on tp/fd/fp/fa/fn for the
        # same field_comparisons input.
        assert top["tp"] == expected_counts["tp"], (
            f"tp mismatch: golden says {expected_counts['tp']}, "
            f"aggregation says {top['tp']}"
        )
        assert top["fd"] == expected_counts["fd"], (
            f"fd mismatch: golden says {expected_counts['fd']}, "
            f"aggregation says {top['fd']}"
        )
        assert top["fn"] == expected_counts["fn"]
        assert top["fa"] == expected_counts["fa"]


@pytest.mark.unit
class TestClassificationErrorsFromTheDocSplitMatcher:
    """Classification errors read from what the doc-split matcher really writes.

    The matcher pairs a ground-truth section with a predicted one only when the
    page set and the class both agree, and reports every other ground-truth
    section as predicted class "No Match" with no pages. A section split in
    three and a section given the wrong class therefore look the same in
    ``section_details_with_order``; only the document's ``predicted_sections``
    tell them apart. The payloads here come from the matcher itself and the
    evaluation service's own ``DocSplitMetrics.to_dict``, so they pin the shape
    the aggregation reads rather than a hand-written copy of it. A section of a
    class excluded from processing, or one whose result failed to load, goes
    through the evaluation's own section loader, from the stub extraction
    writes for it or from a failed read.
    """

    FIXTURE_PATH = os.path.join(
        os.path.dirname(__file__),
        "evaluation",
        "fixtures",
        "doc_split_metrics.input.json",
    )

    @staticmethod
    def _section(section_id, document_class, pages):
        return {
            "section_id": section_id,
            "document_class": {"type": document_class},
            "split_document": {"page_indices": pages},
        }

    @staticmethod
    def _load(section, read):
        """``section`` as the evaluation hands it to the matcher, and any load error.

        ``read`` stands in for the S3 read of the section's result.json.
        """
        from stickler.doc_split.doc_split_classification_metrics import (
            DocSplitClassificationMetrics,
        )

        from idp_common.evaluation.stickler_backend import doc_split

        calculator = DocSplitClassificationMetrics()
        with patch.object(doc_split.s3, "get_json_content", side_effect=read):
            loaded = doc_split.load_sections_for_doc_split([section], calculator)
        return loaded, calculator.errors

    @classmethod
    def _excluded_section(cls, section_id, document_class, page_ids):
        """A section of a class excluded from processing, as the matcher gets it.

        Extraction writes ``build_skipped_stub_result``'s stub as the section's
        result, so the stub is what the evaluation loads for it.
        """
        from idp_common.models import Document, Section
        from idp_common.section_exclusion import build_skipped_stub_result

        section = Section(
            section_id=section_id,
            classification=document_class,
            page_ids=page_ids,
            excluded=True,
            extraction_result_uri=f"s3://out/d.pdf/sections/{section_id}/result.json",
        )
        stub = build_skipped_stub_result(Document(id="d.pdf"), section, "extraction")
        (loaded,), errors = cls._load(section, lambda uri: stub)
        assert errors == []
        return loaded

    @staticmethod
    def _doc_split_metrics(ground_truth, predicted, errors=()):
        """``doc_split_metrics`` as a document's results.json carries it."""
        from stickler.doc_split.doc_split_classification_metrics import (
            DocSplitClassificationMetrics,
        )

        from idp_common.evaluation.models import DocSplitMetrics

        calculator = DocSplitClassificationMetrics()
        calculator.errors.extend(errors)
        calculator.load_sections(
            ground_truth_sections=ground_truth, predicted_sections=predicted
        )
        results = calculator.calculate_all_metrics()
        page_level = results["page_level_accuracy"]
        without_order = results["split_accuracy_without_order"]
        with_order = results["split_accuracy_with_order"]
        metrics = DocSplitMetrics(
            page_level_accuracy=page_level["accuracy"],
            split_accuracy_without_order=without_order["accuracy"],
            split_accuracy_with_order=with_order["accuracy"],
            total_pages=page_level["total_pages"],
            total_splits=without_order["total_sections"],
            correctly_classified_pages=page_level["correct_pages"],
            correctly_split_without_order=without_order["correct_sections"],
            correctly_split_with_order=with_order["correct_sections"],
            page_details=page_level["page_details"],
            section_details_without_order=without_order["section_details"],
            section_details_with_order=with_order["section_details"],
            predicted_sections=calculator.sections_pred,
            errors=results.get("errors", []),
        )
        return json.loads(json.dumps(metrics.to_dict()))

    def test_a_section_split_in_three_is_one_unmatched_error_carrying_the_split(
        self, mock_env
    ):
        """A five-page invoice predicted as three invoices is a split, not a class.

        Read as a wrong class predicted "No Match", it told the reader neither
        what kind of failure it was nor where the pages went. This goes from the
        document's results.json to the run-level payload the panel reads.
        """
        index = import_test_module()
        doc_split_metrics = self._doc_split_metrics(
            [self._section("1", "Invoice", [0, 1, 2, 3, 4])],
            [
                self._section("1", "Invoice", [0, 1]),
                self._section("2", "Invoice", [2, 3]),
                self._section("3", "Invoice", [4]),
            ],
        )
        assert (
            doc_split_metrics["section_details_with_order"][0]["predicted_class"]
            == "No Match"
        )

        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {
                    "PK": "doc#run-1#invoice-5.pdf",
                    "ObjectKey": "run-1/invoice-5.pdf",
                    "EvaluationStatus": "COMPLETED",
                }
            ]
        }
        payload = {
            "overall_metrics": {"weighted_overall_score": 0.9},
            "section_results": [
                {"section_id": "1", "stickler_comparison_result": {"tp": 1}}
            ],
            "doc_split_metrics": doc_split_metrics,
        }
        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = _record_run_files(table, "run-1")
            with patch.object(index, "_load_s3_json", return_value=payload):
                *_, per_doc = index._load_comparison_results("run-1", "test-table")

        run_level = index._collect_classification_errors(per_doc)

        assert run_level["total"] == 1
        assert run_level["errors"] == [
            {
                "doc_key": "run-1/invoice-5.pdf",
                "section_id": "1",
                "kind": "unmatched",
                "expected_class": "Invoice",
                "predicted_class": None,
                "expected_pages": [0, 1, 2, 3, 4],
                "predicted_pages": [],
                "predicted_sections": [
                    {"class": "Invoice", "page_ranges": [[0, 1]]},
                    {"class": "Invoice", "page_ranges": [[2, 3]]},
                    {"class": "Invoice", "page_ranges": [[4, 4]]},
                ],
                "predicted_section_count": 3,
            }
        ]

    def test_a_wrong_class_on_the_right_pages_is_still_a_class_error(self, mock_env):
        """The matcher says "No Match" here too.

        The predicted section covering exactly the expected pages is the
        counterpart, and its class is the one reported.
        """
        index = import_test_module()
        doc_split_metrics = self._doc_split_metrics(
            [self._section("1", "Invoice", [0, 1]), self._section("2", "W2", [2])],
            [self._section("1", "Receipt", [1, 0]), self._section("2", "W2", [2])],
        )
        assert (
            doc_split_metrics["section_details_with_order"][0]["predicted_class"]
            == "No Match"
        )

        errors = index._classification_errors_for_doc("d.pdf", doc_split_metrics)

        assert errors == [
            {
                "doc_key": "d.pdf",
                "section_id": "1",
                "kind": "class",
                "expected_class": "Invoice",
                "predicted_class": "Receipt",
                "expected_pages": [0, 1],
                "predicted_pages": [0, 1],
            }
        ]

    def test_a_class_named_no_match_is_not_taken_for_the_placeholder(self, mock_env):
        """A configured class can itself be named "No Match".

        A section of that class the matcher paired carries the paired section's
        id, so it is reproduced when its pages are, and a page-order error when
        only their order differs.
        """
        index = import_test_module()
        reproduced = self._doc_split_metrics(
            [self._section("1", "No Match", [0, 1])],
            [self._section("1", "No Match", [0, 1])],
        )
        reordered = self._doc_split_metrics(
            [self._section("1", "No Match", [0, 1])],
            [self._section("1", "No Match", [1, 0])],
        )
        details = reproduced["section_details_with_order"][0]
        assert (details["predicted_class"], details["matched_section_id"]) == (
            "No Match",
            "1",
        )

        assert index._classification_errors_for_doc("a.pdf", reproduced) == []
        assert index._classification_errors_for_doc("b.pdf", reordered) == [
            {
                "doc_key": "b.pdf",
                "section_id": "1",
                "kind": "order",
                "expected_class": "No Match",
                "predicted_class": "No Match",
                "expected_pages": [0, 1],
                "predicted_pages": [1, 0],
            }
        ]

    def test_a_moved_boundary_lists_every_predicted_section_over_the_pages(
        self, mock_env
    ):
        """A page taken into the neighbouring section shows up under its class.

        The fixture is the doc-split golden's input: the receipt section was
        predicted one page long, so the statement's first page went to it. Both
        ground-truth sections are unmatched, and the statement's entry says
        which classes its pages went to.
        """
        index = import_test_module()
        with open(self.FIXTURE_PATH) as f:
            spec = json.load(f)
        doc_split_metrics = self._doc_split_metrics(
            spec["ground_truth_sections"], spec["predicted_sections"]
        )

        errors = index._classification_errors_for_doc("d.pdf", doc_split_metrics)

        assert [(e["section_id"], e["kind"]) for e in errors] == [
            ("gt-2", "unmatched"),
            ("gt-3", "unmatched"),
        ]
        assert errors[0]["predicted_sections"] == [
            {"class": "receipt", "page_ranges": [[2, 3]]}
        ]
        assert errors[1]["predicted_sections"] == [
            {"class": "receipt", "page_ranges": [[2, 3]]},
            {"class": "statement", "page_ranges": [[4, 5]]},
        ]

    def test_the_split_carried_on_one_error_is_bounded(self, mock_env):
        """Page by page or packet-wide, the split costs one entry a few hundred bytes.

        The run result is one DynamoDB item, so a section split into hundreds
        of pieces, or a long section that swallowed many ground-truth ones,
        must not grow the entry with the page count.
        """
        index = import_test_module()
        per_page = self._doc_split_metrics(
            [self._section("1", "Invoice", list(range(300)))],
            [self._section(str(i), "Invoice", [i]) for i in range(300)],
        )
        merged = self._doc_split_metrics(
            [self._section(str(i), "Invoice", [2 * i, 2 * i + 1]) for i in range(150)],
            [self._section("1", "Invoice", list(range(300)))],
        )

        (split_error,) = index._classification_errors_for_doc("a.pdf", per_page)
        merged_errors = index._classification_errors_for_doc("b.pdf", merged)

        assert split_error["predicted_section_count"] == 300
        assert split_error["predicted_sections"] == [
            {"class": "Invoice", "page_ranges": [[i, i]]}
            for i in range(index.MAX_PREDICTED_SECTIONS_PER_ERROR)
        ]
        assert len(merged_errors) == 150
        for error in merged_errors:
            assert error["predicted_sections"] == [
                {"class": "Invoice", "page_ranges": [[0, 299]]}
            ]
        for error in [split_error, *merged_errors]:
            assert len(json.dumps(error["predicted_sections"])) < 512

    def test_a_predicted_section_with_gaps_carries_a_run_per_stretch(self, mock_env):
        """Its size in the entry grows with the gaps in its pages, not the pages.

        The section editor accepts any list of page ids, so a predicted
        section's pages need not be contiguous.
        """
        index = import_test_module()
        doc_split_metrics = self._doc_split_metrics(
            [self._section("1", "Invoice", list(range(10)))],
            [
                self._section("1", "Invoice", [0, 1, 2, 3, 6, 7, 8, 9]),
                self._section("2", "Receipt", [4, 5]),
            ],
        )

        (error,) = index._classification_errors_for_doc("d.pdf", doc_split_metrics)

        assert error["kind"] == "unmatched"
        assert error["predicted_section_count"] == 2
        assert error["predicted_sections"] == [
            {"class": "Invoice", "page_ranges": [[0, 3], [6, 9]]},
            {"class": "Receipt", "page_ranges": [[4, 5]]},
        ]

    def test_pages_under_an_excluded_class_are_not_reported_as_uncovered(
        self, mock_env
    ):
        """The evaluation records an excluded section without its class or pages.

        So the matcher pairs nothing with the ground-truth section on its pages,
        and the aggregation cannot tell what the prediction put there. Wrongly
        classified under the excluded class, or rightly against a ground truth
        that records the class in full, the entry is the same, and it must not
        say that no predicted section is on those pages.
        """
        index = import_test_module()
        wrong_class = self._doc_split_metrics(
            [
                self._section("1", "Application", [0, 1]),
                self._section("2", "Form", [2]),
            ],
            [
                self._excluded_section("1", "Instructions", ["1", "2"]),
                self._section("2", "Form", [2]),
            ],
        )
        right_class = self._doc_split_metrics(
            [
                self._section("1", "Application", [0, 1]),
                self._section("2", "Instructions", [2]),
            ],
            [
                self._section("1", "Application", [0, 1]),
                self._excluded_section("2", "Instructions", ["3"]),
            ],
        )
        assert {
            "section_id": "1",
            "document_class": "Unknown",
            "page_indices": [],
        } in wrong_class["predicted_sections"]

        assert index._classification_errors_for_doc("a.pdf", wrong_class) == [
            {
                "doc_key": "a.pdf",
                "section_id": "1",
                "kind": "unmatched",
                "expected_class": "Application",
                "predicted_class": None,
                "expected_pages": [0, 1],
                "predicted_pages": [],
                "predicted_sections": [],
                "predicted_section_count": 0,
                "predicted_sections_incomplete": True,
            }
        ]
        assert index._classification_errors_for_doc("b.pdf", right_class) == [
            {
                "doc_key": "b.pdf",
                "section_id": "2",
                "kind": "unmatched",
                "expected_class": "Instructions",
                "predicted_class": None,
                "expected_pages": [2],
                "predicted_pages": [],
                "predicted_sections": [],
                "predicted_section_count": 0,
                "predicted_sections_incomplete": True,
            }
        ]

    def test_only_pages_no_recorded_section_covers_are_marked(self, mock_env):
        """An excluded section marks only the entries whose pages it could hold.

        An application whose last page the prediction put under the excluded
        class lists its recorded piece and is marked for the rest. An invoice
        the recorded sections cover in full is not marked, although the same
        document holds the excluded section.
        """
        index = import_test_module()
        doc_split_metrics = self._doc_split_metrics(
            [
                self._section("1", "Application", [0, 1, 2, 3]),
                self._section("2", "Invoice", [4, 5, 6]),
            ],
            [
                self._section("1", "Application", [0, 1, 2]),
                self._excluded_section("2", "Instructions", ["4"]),
                self._section("3", "Invoice", [4, 5]),
                self._section("4", "Invoice", [6]),
            ],
        )

        application, invoice = index._classification_errors_for_doc(
            "d.pdf", doc_split_metrics
        )

        assert application["predicted_sections"] == [
            {"class": "Application", "page_ranges": [[0, 2]]}
        ]
        assert application["predicted_section_count"] == 1
        assert application["predicted_sections_incomplete"] is True
        assert invoice["predicted_sections"] == [
            {"class": "Invoice", "page_ranges": [[4, 5]]},
            {"class": "Invoice", "page_ranges": [[6, 6]]},
        ]
        assert "predicted_sections_incomplete" not in invoice

    def test_coverage_is_read_from_every_recorded_section_not_the_listed_ones(
        self, mock_env
    ):
        """Pages on a recorded section the entry does not list are covered.

        An entry lists at most ``MAX_PREDICTED_SECTIONS_PER_ERROR`` predicted
        sections. An invoice predicted page by page in more pieces than that,
        in a document whose baseline and prediction both hold an excluded
        section, has its last pages on pieces the entry does not list. Its
        pages are checked against every recorded section, so it is not marked.
        """
        index = import_test_module()
        pieces = index.MAX_PREDICTED_SECTIONS_PER_ERROR + 2
        last_page_id = str(pieces + 1)
        doc_split_metrics = self._doc_split_metrics(
            [
                self._section("1", "Invoice", list(range(pieces))),
                self._excluded_section("2", "Instructions", [last_page_id]),
            ],
            [
                *(self._section(str(i + 1), "Invoice", [i]) for i in range(pieces)),
                self._excluded_section(str(pieces + 1), "Instructions", [last_page_id]),
            ],
        )
        assert {
            "section_id": str(pieces + 1),
            "document_class": "Unknown",
            "page_indices": [],
        } in doc_split_metrics["predicted_sections"]

        (invoice,) = index._classification_errors_for_doc("d.pdf", doc_split_metrics)

        assert invoice["kind"] == "unmatched"
        assert invoice["predicted_section_count"] == pieces
        assert invoice["predicted_sections"] == [
            {"class": "Invoice", "page_ranges": [[i, i]]}
            for i in range(index.MAX_PREDICTED_SECTIONS_PER_ERROR)
        ]
        assert "predicted_sections_incomplete" not in invoice

    def test_a_section_whose_result_failed_to_load_is_not_reported_as_absent(
        self, mock_env
    ):
        """The evaluation leaves such a section out and notes it in ``errors``."""
        from idp_common.models import Section

        index = import_test_module()
        unreadable = Section(
            section_id="1",
            classification="Invoice",
            page_ids=["1", "2"],
            extraction_result_uri="s3://out/d.pdf/sections/1/result.json",
        )

        def read(uri):
            raise OSError("AccessDenied")

        loaded, load_errors = self._load(unreadable, read)
        assert loaded == []
        assert len(load_errors) == 1
        doc_split_metrics = self._doc_split_metrics(
            [self._section("1", "Invoice", [0, 1]), self._section("2", "Receipt", [2])],
            [self._section("2", "Receipt", [2])],
            errors=load_errors,
        )

        assert index._classification_errors_for_doc("d.pdf", doc_split_metrics) == [
            {
                "doc_key": "d.pdf",
                "section_id": "1",
                "kind": "unmatched",
                "expected_class": "Invoice",
                "predicted_class": None,
                "expected_pages": [0, 1],
                "predicted_pages": [],
                "predicted_sections": [],
                "predicted_section_count": 0,
                "predicted_sections_incomplete": True,
            }
        ]

    def test_a_ground_truth_section_recorded_without_pages_is_marked(self, mock_env):
        """A baseline section of an excluded class is recorded without pages too.

        Against a prediction that classifies those pages in full, the
        ground-truth section has no pages to compare, so its entry is marked.
        Against a prediction that excludes the class too, the two empty records
        pair and nothing is reported.
        """
        index = import_test_module()
        baseline = [
            self._section("1", "Application", [0, 1]),
            self._excluded_section("2", "Instructions", ["3"]),
        ]
        classified = self._doc_split_metrics(
            baseline,
            [
                self._section("1", "Application", [0, 1]),
                self._section("2", "Instructions", [2]),
            ],
        )
        excluded = self._doc_split_metrics(
            baseline,
            [
                self._section("1", "Application", [0, 1]),
                self._excluded_section("2", "Instructions", ["3"]),
            ],
        )

        assert index._classification_errors_for_doc("a.pdf", classified) == [
            {
                "doc_key": "a.pdf",
                "section_id": "2",
                "kind": "unmatched",
                "expected_class": "Unknown",
                "predicted_class": None,
                "expected_pages": [],
                "predicted_pages": [],
                "predicted_sections": [],
                "predicted_section_count": 0,
                "predicted_sections_incomplete": True,
            }
        ]
        assert index._classification_errors_for_doc("b.pdf", excluded) == []


@pytest.mark.unit
class TestEmptyValueCalibration:
    """Empty predictions are reported beside the calibration metrics (#2052).

    The evaluation service drops ``None`` predictions before Stickler builds its
    models, so ``prediction_confidences`` never scores a missed field and the
    run-level AUROC is computed without one. A scorer that rates missed fields
    higher than found ones (#2033) was invisible in it.
    """

    @staticmethod
    def _row(path, expected, actual, match):
        return {
            "field_path": path,
            "expected_key": path,
            "actual_key": path,
            "expected_value": expected,
            "actual_value": actual,
            "match": match,
            "score": 1.0 if match else 0.0,
        }

    def test_high_confidence_on_missed_fields_is_reported(self, mock_env):
        """A synthetic run whose missed fields carry the highest confidence.

        Found values: 10 correct at 0.6 and 2 wrong at 0.3, so the existing
        AUROC over found values reads a perfect 1.0. Empty predictions: 4 missed
        fields at 0.95 and 2 correctly empty fields at 0.4. Counted, the
        scorer ranks correct below wrong, which the block must say.
        """
        index = import_test_module()
        found = [self._row(f"F{i}", "v", "v", True) for i in range(10)]
        found_wrong = [self._row(f"W{i}", "v", "x", False) for i in range(2)]
        missed = [self._row(f"M{i}", "v", None, False) for i in range(4)]
        correctly_empty = [self._row(f"E{i}", None, None, True) for i in range(2)]
        current = {
            "field_comparisons": found + found_wrong + missed + correctly_empty,
            "prediction_confidences": {
                **{r["actual_key"]: 0.6 for r in found},
                **{r["actual_key"]: 0.3 for r in found_wrong},
            },
            "empty_prediction_confidences": {
                **{r["actual_key"]: 0.95 for r in missed},
                **{r["actual_key"]: 0.4 for r in correctly_empty},
            },
            "confusion_matrix": {"tp": 10, "fp": 0, "tn": 2, "fn": 4, "fd": 2},
            "_idp_source": {"doc_key": "a.pdf", "section_id": "1"},
        }
        # A section written before the writer recorded empty-value confidences:
        # its missed field is counted but cannot be scored.
        legacy = {
            "field_comparisons": [
                self._row("F0", "v", "v", True),
                self._row("M9", "v", None, False),
            ],
            "prediction_confidences": {"F0": 0.6},
            "confusion_matrix": {"tp": 1, "fp": 0, "tn": 0, "fn": 1},
            "_idp_source": {"doc_key": "b.pdf", "section_id": "1"},
        }
        with patch.object(index, "_load_comparison_results") as mock_load:
            mock_load.return_value = (
                [current, legacy],
                {"a.pdf": 0.8, "b.pdf": 0.5},
                {},
                [],
                {},
            )
            result = index.aggregate_test_run_with_stickler("run-1", "table")

        confidence = result["confidence_metrics"]
        # The existing figure keeps its meaning: found values only.
        assert confidence["overall"]["auroc"]["value"] == pytest.approx(1.0)

        empty = confidence["empty_values"]
        assert (empty["count"], empty["wrong"], empty["with_confidence"]) == (7, 5, 6)
        assert empty["sections_without_record"] == 1
        # Over empty predictions alone every wrong one outranks every right one.
        assert empty["overall"]["auroc"]["value"] == pytest.approx(0.0)
        # Over all fields: 13 correct, 6 wrong; correct beat wrong in 11*2 + 2*2
        # = 26 of 78 pairs.
        assert empty["including_empty"]["auroc"]["value"] == pytest.approx(26 / 78)
        assert "brier" in empty["overall"] and "brier_score" not in empty["overall"]

    def test_stored_out_of_range_confidence_does_not_lose_the_block(self, mock_env):
        """A result written before #2295 can carry an unscoreable value.

        ``ConfidencePair`` raised on it, and the caller's ``try`` then dropped the
        whole ``empty_values`` block for the run. The value is now skipped.
        """
        index = import_test_module()
        stored = {
            "field_comparisons": [
                self._row("F0", "v", "v", True),
                self._row("M0", "v", None, False),
                self._row("M1", "v", None, False),
                self._row("M2", "v", None, False),
            ],
            "prediction_confidences": {"F0": 0.6},
            "empty_prediction_confidences": {
                "M0": 2.0,
                "M1": float("nan"),
                "M2": 0.9,
            },
        }
        empty = index._empty_value_confidence_metrics([stored])
        assert (empty["count"], empty["wrong"], empty["with_confidence"]) == (3, 3, 1)

    def test_accumulator_skips_an_unscoreable_stored_confidence(self, mock_env):
        """The main calibration feed applies the same rule as the empty-value one."""
        index = import_test_module()
        acc = index._IndexCollapsingConfidenceAccumulator()
        acc.accumulate(
            {
                "field_comparisons": [
                    self._row("F0", "v", "v", True),
                    self._row("F1", "v", "x", False),
                ],
                "prediction_confidences": {"F0": 100.0, "F1": 0.4},
            },
            None,
        )
        assert set(acc.compute()["fields"]) == {"F1"}


@pytest.mark.unit
class TestOnlyTheRunsOwnDocumentsAreScored:
    """The tracking-table scan matches every key that starts with the run id, which
    includes a document stored under the run's folder by an upload and a document
    whose key merely begins with the run id. Neither is one of the run's documents,
    so neither may contribute to its scores."""

    def test_a_document_the_run_did_not_submit_is_not_loaded(self, mock_env):
        index = import_test_module()
        table = MagicMock()
        table.scan.return_value = {
            "Items": [
                {"ObjectKey": "run-1/own.pdf", "EvaluationStatus": "COMPLETED"},
                {
                    "ObjectKey": "run-1/stored-later.pdf",
                    "EvaluationStatus": "COMPLETED",
                },
                {"ObjectKey": "run-1x.pdf", "EvaluationStatus": "COMPLETED"},
            ]
        }
        table.get_item.return_value = {"Item": {"Files": ["own.pdf"]}}
        loaded = []

        def load(uri):
            loaded.append(uri)
            return {
                "overall_metrics": {"weighted_overall_score": 0.5},
                "section_results": [
                    {"section_id": "1", "stickler_comparison_result": {"tp": 1}}
                ],
            }

        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = table
            with patch.object(index, "_load_s3_json", side_effect=load):
                _r, scores, *_ = index._load_comparison_results("run-1", "t")

        assert set(scores) == {"run-1/own.pdf"}
        assert len(loaded) == 1 and "run-1/own.pdf/" in loaded[0]
        assert table.get_item.call_args.kwargs["Key"] == {
            "PK": "testrun#run-1",
            "SK": "metadata",
        }

    def test_a_run_with_no_record_scores_nothing(self, mock_env):
        index = import_test_module()
        table = MagicMock()
        table.scan.return_value = {
            "Items": [{"ObjectKey": "run-1/x.pdf", "EvaluationStatus": "COMPLETED"}]
        }
        table.get_item.return_value = {}

        with patch.object(index, "dynamodb") as mock_dynamodb:
            mock_dynamodb.Table.return_value = table
            with patch.object(index, "_load_s3_json") as load:
                _r, scores, *_ = index._load_comparison_results("run-1", "t")

        load.assert_not_called()
        assert scores == {}
