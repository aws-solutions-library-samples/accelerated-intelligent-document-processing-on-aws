# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The benchmark audit counts how often structured outputs actually constrained a
section, so a structured-output arm can tell "no effect" from "never applied"."""

from __future__ import annotations

from harness_import import harness_module

analyze = harness_module("analyze")


def test_structured_outputs_is_counted_apart_from_its_skips():
    sections = [
        {"metadata": {"structured_output": {"requested": True, "applied": True}}},
        {"metadata": {"structured_output": {"requested": True, "applied": True}}},
        {
            "metadata": {
                "structured_output": {
                    "requested": True,
                    "applied": False,
                    "skipped": "the class schema does not fit structured outputs",
                }
            }
        },
        {
            "metadata": {
                "structured_output": {
                    "requested": True,
                    "applied": False,
                    "rejected": "Schema is too complex",
                }
            }
        },
    ]
    out = analyze.score_audit_metadata(sections)
    assert out["structured_output_requested"] == 4
    assert out["structured_output_applied_rate"] == 0.5
    assert out["structured_output_skips"] == {
        "the class schema does not fit structured outputs": 1,
        "rejected: Schema is too complex": 1,
    }


def test_a_run_without_it_reports_none():
    out = analyze.score_audit_metadata([{"metadata": {}}])
    assert out["structured_output_requested"] is None
    assert out["structured_output_applied_rate"] is None
    assert out["structured_output_skips"] is None
