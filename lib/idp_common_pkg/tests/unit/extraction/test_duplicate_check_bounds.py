# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""#3034: the shard merge's suspected-duplicate check is near-linear and time-bounded.

The check (#2857) runs on a list with no ``x-aws-idp-row-key`` inside the
extraction invocation, after the shards. It compared every pair of rows from
different shards, normalising both values again for each pair, and its only
bound was a 1,000-row cap, above which the list was skipped with nothing said.
These tests pin that rows are compared only with rows sharing a value, that a
list larger than the old cap is checked, that the check stops at the
invocation's deadline, and that the section reports a check that stopped.
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from idp_common.extraction import runtime

pytestmark = pytest.mark.unit


class _Row(BaseModel):
    ref: str | None = None
    currency: str | None = None
    amount: float | None = None


class _Doc(BaseModel):
    rows: list[_Row] | None = None


def _shards(*row_lists: list[dict[str, Any]]):
    return [
        (_Doc(rows=rows), {"metering": {}, "_shard_page_range": [i * 5, i * 5 + 4]})
        for i, rows in enumerate(row_lists)
    ]


def _distinct(count: int, offset: int) -> list[dict[str, Any]]:
    # Every row shares "USD" with every other row, which is the shape that made
    # the pairwise check quadratic: one common value, nothing else in common.
    return [
        {"ref": f"R-{offset + i}", "currency": "USD", "amount": float(offset + i)}
        for i in range(count)
    ]


class _CountingDuplicate:
    def __init__(self) -> None:
        self.calls = 0
        self._real = runtime._likely_duplicate

    def __call__(self, a, b):
        self.calls += 1
        return self._real(a, b)


def test_a_list_larger_than_the_old_cap_is_checked_and_finds_its_pair():
    first = _distinct(1500, 0)
    second = _distinct(1500, 10_000)
    # One record both shards extracted, the second copy missing its amount.
    second.append({"ref": "R-7", "currency": "USD"})
    merged, metering, _ = runtime._merge_shard_results(_shards(first, second), _Doc)
    assert len(merged["rows"]) == 3001  # reported, never changed
    found = metering["_shard_suspected_duplicate_rows"]
    assert found == [
        {"field": "rows", "pairs": 1, "rows": [7, 3000], "examples": [[7, 3000]]}
    ]


def test_rows_are_compared_only_with_rows_that_share_a_rare_value():
    # Under the old 1,000-row cap, so the pairwise check would have run.
    first = _distinct(450, 0)
    second = _distinct(450, 10_000)
    counter = _CountingDuplicate()
    with patch.object(runtime, "_likely_duplicate", counter):
        _, metering, _ = runtime._merge_shard_results(_shards(first, second), _Doc)
    assert "_shard_suspected_duplicate_rows" not in metering
    # Pairwise, this list is 202,500 cross-shard comparisons. Only values held by
    # at most DUPLICATE_CHECK_BLOCK_LIMIT rows bring rows together, and none here
    # is shared across shards except the currency, so nothing is compared.
    assert counter.calls == 0


def test_identical_rows_are_counted_without_comparing_every_pair():
    row = {"ref": "R-1", "currency": "USD", "amount": 5.0}
    first = [dict(row) for _ in range(300)]
    second = [dict(row) for _ in range(300)]
    counter = _CountingDuplicate()
    with patch.object(runtime, "_likely_duplicate", counter):
        _, metering, _ = runtime._merge_shard_results(_shards(first, second), _Doc)
    (found,) = metering["_shard_suspected_duplicate_rows"]
    assert found["pairs"] == 300 * 300  # every cross-shard pair, none within a shard
    # The listed rows are bounded, because the record is persisted; the count is not.
    assert found["rows"] == list(range(runtime.DUPLICATE_CHECK_MAX_REPORTED_ROWS))
    assert found["rows_total"] == 600
    assert len(found["examples"]) == 10
    assert counter.calls == 0


def test_the_check_stops_at_the_invocation_deadline_and_says_so():
    first = _distinct(200, 0)
    second = _distinct(200, 10_000)
    # Less time left than the check's reserve: it stops at its first clock read.
    deadline = time.time() + runtime.DUPLICATE_CHECK_RESERVE_SECONDS - 5
    with patch(
        "idp_common.lambda_deadline.get_lambda_deadline_epoch",
        return_value=deadline,
    ):
        merged, metering, _ = runtime._merge_shard_results(_shards(first, second), _Doc)
    assert len(merged["rows"]) == 400
    (found,) = metering["_shard_suspected_duplicate_rows"]
    assert found["stopped_at_deadline"] is True
    assert found["rows_checked"] == runtime._DUPLICATE_CHECK_CLOCK_EVERY
    assert found["rows_to_check"] == 400
    assert found["pairs"] == 0

    # A list shorter than one clock interval is checked in full and not reported
    # as incomplete, however little time is left.
    short = [{"ref": "R-1", "currency": "USD", "amount": 1.0}]
    with patch(
        "idp_common.lambda_deadline.get_lambda_deadline_epoch",
        return_value=deadline,
    ):
        _, metering, _ = runtime._merge_shard_results(
            _shards(short, [{"ref": "R-1", "currency": "USD"}]), _Doc
        )
    (found,) = metering["_shard_suspected_duplicate_rows"]
    assert "stopped_at_deadline" not in found
    assert found["pairs"] == 1

    # With time left, the same check runs to the end.
    first = [{"ref": "R-1", "currency": "USD", "amount": 1.0}]
    second = [{"ref": "R-1", "currency": "USD"}]
    with patch(
        "idp_common.lambda_deadline.get_lambda_deadline_epoch",
        return_value=time.time() + 900,
    ):
        _, metering, _ = runtime._merge_shard_results(_shards(first, second), _Doc)
    (found,) = metering["_shard_suspected_duplicate_rows"]
    assert "stopped_at_deadline" not in found
    assert found["pairs"] == 1


def test_a_stopped_check_is_reported_on_the_section():
    from idp_common.config.models import IDPConfig
    from idp_common.extraction.service import ExtractionService

    svc = ExtractionService(config=IDPConfig(**{"extraction": {"mode": "advanced"}}))
    svc._reset_context()
    svc._class_schema = {"type": "object", "properties": {}}
    issues = svc._build_extraction_issues(
        extracted_fields={"rows": [{"ref": "A"}] * 2},
        metadata={
            "shard_suspected_duplicate_rows": [
                {
                    "field": "rows",
                    "pairs": 0,
                    "rows": [],
                    "examples": [],
                    "stopped_at_deadline": True,
                    "rows_checked": 64,
                    "rows_to_check": 400,
                }
            ]
        },
        section_id="1",
    )
    codes = [i.code for i in issues]
    assert ExtractionService.SUSPECTED_DUPLICATE_ROWS_CODE not in codes
    issue = next(
        i for i in issues if i.code == ExtractionService.DUPLICATE_CHECK_INCOMPLETE_CODE
    )
    assert issue.severity == "info"
    assert "64 of 400" in issue.message
    assert issue.details == {"fields": ["rows"], "rows_checked": {"rows": 64}}


def test_the_check_leaves_the_correction_pass_room_to_start():
    """The opt-in correction pass runs after the merge in the same invocation and
    does not start with less than its floor plus its reserve left, so a check that
    ran to its own stop with less left would silently skip the pass."""
    from idp_common.extraction import correction_pass

    assert runtime.DUPLICATE_CHECK_RESERVE_SECONDS >= (
        correction_pass.MIN_SECONDS + correction_pass.RESERVE_SECONDS
    )
