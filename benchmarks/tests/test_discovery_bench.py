# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The discovery output quality benchmark's scoring (benchmarks/harness/discovery_bench.py).

The published figures (classes recovered, purity, adjusted Rand index, names that
agree, field recall) come from these functions, so they are pinned on inputs whose
answers can be worked out by hand.
"""

from __future__ import annotations

import threading

import pytest
from harness_import import harness_module

db = harness_module("discovery_bench")


INVOICE = {
    "type": "object",
    "$defs": {
        "LineItem": {
            "type": "object",
            "properties": {
                "Description": {"type": "string"},
                "Amount": {"type": "number"},
            },
        }
    },
    "properties": {
        "Agency": {"type": "string"},
        "LineItems": {"type": "array", "items": {"$ref": "#/$defs/LineItem"}},
    },
}


def test_leaves_follow_a_defs_reference():
    assert db.leaves(INVOICE) == ["Agency", "Description", "Amount"]


def test_leaves_follow_nested_objects_and_stop_on_a_cycle():
    schema = {
        "$defs": {
            "Node": {"properties": {"name": {}, "child": {"$ref": "#/$defs/Node"}}}
        },
        "properties": {
            "root": {"$ref": "#/$defs/Node"},
            "box": {"properties": {"x": {}}},
        },
    }
    # The second visit to Node is a leaf named for its property, not a loop.
    assert db.leaves(schema) == ["name", "child", "x"]


def test_norm_folds_case_and_punctuation():
    assert db.norm("Box_A Employee-SSN") == "boxaemployeessn"


def test_field_recall_matches_equal_and_contained_names():
    proposed = {
        "properties": {
            "agency_name": {},
            "items": {"items": {"properties": {"description": {}, "total": {}}}},
        }
    }
    # Agency is in agency_name, Description matches, Amount matches nothing.
    assert db.field_recall(INVOICE, proposed) == pytest.approx(2 / 3)


def test_score_on_a_hand_worked_clustering():
    truth = {
        "a1": {"class": "A"},
        "a2": {"class": "A"},
        "b1": {"class": "B"},
        "b2": {"class": "B"},
        "c1": {"class": "C"},
        "c2": {"class": "C"},
    }
    # B is split across two clusters; one C document is noise.
    assignment = {"a1": 0, "a2": 0, "b1": 1, "b2": 2, "c1": 3, "c2": -1}
    classes = [
        {"cluster_id": 0, "classification": "A-Form", "json_schema": {}},
        {"cluster_id": 1, "classification": "Other", "json_schema": {}},
        {"cluster_id": 2, "classification": "Other", "json_schema": {}},
        {"cluster_id": 3, "classification": "C-Report", "json_schema": {}},
    ]
    scores = db.score(truth, assignment, classes, {})
    assert scores["classes_true"] == 3
    assert scores["classes_proposed"] == 4
    assert scores["noise_documents"] == 1
    assert scores["purity"] == 1.0
    assert scores["split_classes"] == 1
    assert scores["merged_clusters"] == 0
    # Each class has a cluster with at least half of its documents.
    assert scores["classes_recovered"] == 3
    perfect = db.score(
        truth,
        {"a1": 0, "a2": 0, "b1": 1, "b2": 1, "c1": 2, "c2": 2},
        classes[:3],
        {},
    )
    assert perfect["adjusted_rand"] == 1.0
    assert scores["adjusted_rand"] < 1.0


def test_usage_adds_are_not_lost_across_threads():
    usage = db.Usage()

    def work() -> None:
        for _ in range(2000):
            usage.add("m", {"inputTokens": 1})

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert usage.by_model["m"]["inputTokens"] == 16000
