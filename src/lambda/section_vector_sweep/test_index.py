# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The section vector sweep handler: segments, the deadline, the combined result.

The sweep itself is ``idp_common.section_vectors.sweep_expired`` and is tested
there; this suite pins what the handler adds.
"""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.unit

_INDEX = Path(__file__).with_name("index.py")


def _load():
    name = "section_vector_sweep_index_under_test"
    spec = importlib.util.spec_from_file_location(name, _INDEX)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _context(remaining_ms):
    return SimpleNamespace(get_remaining_time_in_millis=lambda: remaining_ms)


def test_every_segment_is_swept_once_and_the_results_are_summed(monkeypatch):
    monkeypatch.setenv(
        "SECTION_VECTOR_INDEX_ARN",
        "arn:aws:s3vectors:us-east-1:111122223333:bucket/b/index/sections",
    )
    index = _load()
    calls = []

    def sweep(**kwargs):
        calls.append(kwargs["segment_index"])
        assert kwargs["segment_count"] == index.SEGMENTS
        return {"scanned": 10, "deleted": 1, "complete": 1}

    with patch.object(index.section_vectors, "sweep_expired", side_effect=sweep):
        result = index.handler({}, _context(900_000))
    assert sorted(calls) == list(range(index.SEGMENTS))
    assert result == {
        "scanned": 10 * index.SEGMENTS,
        "deleted": index.SEGMENTS,
        "complete": 1,
    }


def test_one_unfinished_segment_makes_the_run_unfinished(monkeypatch):
    monkeypatch.setenv(
        "SECTION_VECTOR_INDEX_ARN",
        "arn:aws:s3vectors:us-east-1:111122223333:bucket/b/index/sections",
    )
    index = _load()

    def sweep(**kwargs):
        return {
            "scanned": 1,
            "deleted": 0,
            "complete": int(kwargs["segment_index"] != 3),
        }

    with patch.object(index.section_vectors, "sweep_expired", side_effect=sweep):
        assert index.handler({}, _context(900_000))["complete"] == 0


def test_the_deadline_leaves_the_safety_margin(monkeypatch):
    monkeypatch.setenv(
        "SECTION_VECTOR_INDEX_ARN",
        "arn:aws:s3vectors:us-east-1:111122223333:bucket/b/index/sections",
    )
    index = _load()
    seen = []

    def sweep(**kwargs):
        seen.append(kwargs["deadline"])
        return {"scanned": 0, "deleted": 0, "complete": 1}

    with (
        patch.object(index.time, "monotonic", return_value=1000.0),
        patch.object(index.section_vectors, "sweep_expired", side_effect=sweep),
    ):
        index.handler({}, _context(300_000))
    assert set(seen) == {1000.0 + 300 - index.SAFETY_MARGIN_SECONDS}
